"""Buy the 1-minute bars of every entry day the registered rules need, within a budget (Databento XNAS.ITCH).

    python fetch_minutes.py --snapshot ~/miner-data/momentum/snapshot-<hash>.parquet            # free estimate
    python fetch_minutes.py --snapshot ... --buy --budget 20                                     # buy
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

from dataminer.momentum import MomentumConfig, read_snapshot
from dataminer.momentum._minute import BudgetExceeded, MinuteSource, MinuteStore, estimate, fetch, plan_requests
from dataminer.momentum._research import build_universe, rule_pairs

HERE = Path(__file__).resolve().parent
KEY_FILE = Path.home() / '.config' / 'databento' / 'key'
MAX_ROUNDS = 5


def client():
    import databento
    key = os.environ.get('DATABENTO_API_KEY') or KEY_FILE.read_text().strip()
    return databento.Historical(key)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--snapshot', type=Path, required=True)
    parser.add_argument('--registry', type=Path, default=HERE / 'experiments.yaml')
    parser.add_argument('--minutes', type=Path, default=Path.home() / 'miner-data' / 'minute')
    parser.add_argument('--buy', action='store_true')
    parser.add_argument('--budget', type=float, default=0.0, help='USD cap for this invocation')
    args = parser.parse_args()
    registry, cfg = yaml.safe_load(args.registry.read_text()), MomentumConfig()
    universe = build_universe(read_snapshot(args.snapshot), cfg)
    sessions = universe.sessions[universe.sessions >= pd.Timestamp(registry['sample_start'])]
    store, vendor, spent = MinuteStore(args.minutes), client(), 0.0
    for round_no in range(1, MAX_ROUNDS + 1):
        source = MinuteSource(store)
        rule_pairs(universe, cfg, registry, sessions[0], sessions[-1], source)
        plan = plan_requests(source.wants, store)
        costs = estimate(vendor, plan)
        total = sum(c for c in costs.values() if c is not None)
        print(f'round {round_no}: {len(plan)} days, {sum(map(len, plan.values()))} ticker-days, '
              f'estimated ${total:.2f}; spent so far ${spent:.2f}', flush=True)
        if not plan or not args.buy:
            return 0
        try:
            spent += fetch(vendor, plan, store, budget=args.budget - spent)
        except BudgetExceeded as refused:
            print(f'refused: {refused}', file=sys.stderr)
            return 2
    print(f'still missing after {MAX_ROUNDS} rounds', file=sys.stderr)
    return 1


if __name__ == '__main__':
    sys.exit(main())
