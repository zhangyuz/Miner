"""Run one phase-A segment of the momentum breakout study (spec §6.6).

    python run.py --snapshot ~/miner-data/momentum/snapshot-<hash>.parquet --segment train
    python run.py --freeze                      # before the validation segment
Writes ~/miner-data/momentum/runs/<segment>-<config_hash>/{summary.json, trades.parquet, report.md}.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

import pandas as pd
import yaml

from dataminer.momentum import MomentumConfig, config_hash, read_snapshot, segments
from dataminer.momentum._minute import MinuteSource, MinuteStore, VenueDaily, volume_profile
from dataminer.momentum._research import fallback_count, build_universe, run_segment, summarise
from dataminer.momentum._runner import RunGuardError, check_can_run, freeze, write_final_done
from report import write_report

HERE = Path(__file__).resolve().parent
OUT = Path.home() / 'miner-data' / 'momentum'
MINUTES = Path.home() / 'miner-data' / 'minute'


def commit() -> str:
    return subprocess.run(['git', 'rev-parse', 'HEAD'], capture_output=True, text=True, cwd=HERE).stdout.strip()


def save(run_dir: Path, result: dict, meta: dict) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    trades = pd.concat([rule['r'].assign(rule=name) for name, rule in result['rules'].items()], ignore_index=True)
    trades['month'] = trades['month'].astype(str)
    trades.to_parquet(run_dir / 'trades.parquet', index=False)
    result['matched'].to_parquet(run_dir / 'matched.parquet', index=False)
    (run_dir / 'summary.json').write_text(json.dumps({'meta': meta, **summarise(result)}, indent=2, default=str))
    write_report(run_dir)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--snapshot', type=Path)
    parser.add_argument('--segment', choices=['train', 'validation', 'final'])
    parser.add_argument('--freeze', action='store_true')
    parser.add_argument('--registry', type=Path, default=HERE / 'experiments.yaml')
    parser.add_argument('--out', type=Path, default=OUT)
    parser.add_argument('--minutes', type=Path, default=MINUTES)
    args = parser.parse_args()
    cfg = MomentumConfig()
    cfg_hash, runs, lock = config_hash(cfg), args.out / 'runs', args.out / 'registry.lock'
    runs.mkdir(parents=True, exist_ok=True)
    try:
        if args.freeze:
            freeze(lock, args.registry, cfg_hash, runs)
            print(f'frozen: {lock}')
            return 0
        check_can_run(args.segment, runs, lock, args.registry, cfg_hash)
    except RunGuardError as refused:
        print(f'refused: {refused}', file=sys.stderr)
        return 2
    registry = yaml.safe_load(args.registry.read_text())
    snapshot_sha = json.loads(args.snapshot.with_suffix('.json').read_text())['sha256']
    universe = build_universe(read_snapshot(args.snapshot), cfg)
    segs = segments(universe.sessions, start=pd.Timestamp(registry.get('sample_start', '2010-01-01')))
    store = MinuteStore(args.minutes)
    train = segs['train']
    source = MinuteSource(store, venue=VenueDaily(args.minutes),
                          profile=volume_profile(store, train[0].date(), train[1].date()))  # train days only
    result = run_segment(universe, segs, args.segment, cfg, registry, minutes=source)
    missing = sum(len(v) for v in source.wants.values())
    fallbacks = fallback_count(result, registry)  # bought-but-empty days and ticker mismatches included
    if missing or fallbacks:
        print(f'{missing} entry days never bought (run fetch_minutes.py); {fallbacks} minute-mode trades on the '
              f'daily fallback', file=sys.stderr)
        if args.segment != 'train':
            return 3  # nothing written: a guarded segment must not run on the daily fallback
    meta = {'segment': args.segment, 'snapshot_sha256': snapshot_sha, 'config_hash': cfg_hash, 'commit': commit(),
            'minute_fallbacks': fallbacks, 'minute_sha256': source.digest()}  # minute data and RVOL baseline used
    run_dir = runs / f'{args.segment}-{cfg_hash}'
    save(run_dir, result, meta)
    if args.segment == 'final':
        write_final_done(runs, snapshot_sha, meta['commit'], result['veto'])
    print(run_dir / 'report.md')
    return 0


if __name__ == '__main__':
    sys.exit(main())
