"""Momentum research program (docs/superpowers/specs/2026-12-03-momentum-research-program-design.md).

    python program.py --snapshot S --develop     # steps 2-4 on data to the last test window (never the holdout)
    python program.py --snapshot S --freeze      # lock registry, config, minute data and the holdout rule
    python program.py --snapshot S --holdout     # once, on the user's go-ahead
Writes ~/miner-data/momentum-program/{develop/, program.lock, holdout/, holdout.done}.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

from dataminer.momentum import config_hash, read_snapshot
from dataminer.momentum._minute import MinuteSource, MinuteStore, VenueDaily, volume_profile
from dataminer.momentum._program import GridPoint, load_program
from dataminer.momentum._program_run import develop, holdout, holdout_cutoff
from dataminer.momentum._runner import (RunGuardError, check_holdout, freeze_program, render_program_report,
                                        write_holdout_done, write_tables)

HERE = Path(__file__).resolve().parent
OUT = Path.home() / 'miner-data' / 'momentum-program'
MINUTES = Path.home() / 'miner-data' / 'minute'


def commit() -> str:
    return subprocess.run(['git', 'rev-parse', 'HEAD'], capture_output=True, text=True, cwd=HERE).stdout.strip()


def never_bought(*sources: MinuteSource) -> int:
    return sum(len(v) for s in sources for v in s.wants.values())


def run_develop(args, program, cfg_hash: str) -> int:
    store, venue = MinuteStore(args.minutes), VenueDaily(args.minutes)
    minutes = MinuteSource(store)
    fold_sources = []

    def minutes_for(fold):  # RVOL profile fitted on stored days up to the fold's cutoff only
        source = MinuteSource(store, venue=venue,
                              profile=volume_profile(store, program.folds.train_start, fold.cutoff.date()))
        fold_sources.append(source)
        return source

    summary, tables = develop(program, read_snapshot(args.snapshot), minutes, minutes_for)
    missing = never_bought(minutes, *fold_sources)
    if missing:
        print(f'{missing} entry days never bought: run fetch_minutes.py --program first', file=sys.stderr)
    meta = {'snapshot_sha256': json.loads(args.snapshot.with_suffix('.json').read_text())['sha256'],
            'config_hash': cfg_hash, 'commit': commit(), 'minute_sha256': minutes.digest(), 'never_bought': missing}
    out = args.out / 'develop'
    out.mkdir(parents=True, exist_ok=True)
    write_tables(tables, out)
    (out / 'summary.json').write_text(json.dumps({'meta': meta, **summary}, indent=2, default=str))
    (out / 'report.md').write_text(render_program_report(summary, meta))
    print(out / 'report.md')
    return 0


def run_freeze(args, cfg_hash: str) -> int:
    summary = json.loads((args.out / 'develop' / 'summary.json').read_text())
    if summary['meta']['never_bought']:
        print('refused: the development run had never-bought minute days', file=sys.stderr)
        return 2
    freeze_program(args.out / 'program.lock', args.registry, cfg_hash, commit(), summary['meta']['minute_sha256'],
                   summary, args.out / 'holdout.done')
    print(f"frozen: {args.out / 'program.lock'}")
    return 0


def run_holdout(args, program, cfg_hash: str) -> int:
    lock = check_holdout(args.out / 'program.lock', args.registry, cfg_hash, args.out / 'holdout.done')
    frame, store = read_snapshot(args.snapshot), MinuteStore(args.minutes)
    profile = volume_profile(store, program.folds.train_start, holdout_cutoff(frame, program).date())  # as the folds
    minutes = MinuteSource(store, venue=VenueDaily(args.minutes), profile=profile)
    result, trades = holdout(program, frame, GridPoint(**lock['holdout_point']), lock['holdout_filters'], minutes)
    if never_bought(minutes) or not result['minute_share'] >= program.thresholds.min_minute_share:
        print(f"refused: minute coverage {result['minute_share']:.2%}, {never_bought(minutes)} days never bought; "
              f'nothing written, buy the data and run again', file=sys.stderr)
        return 3
    out = args.out / 'holdout'
    out.mkdir(parents=True, exist_ok=True)
    trades.astype({'month': str}).to_parquet(out / 'trades.parquet', index=False)
    (out / 'result.json').write_text(json.dumps({'lock': lock, 'commit': commit(), **result}, indent=2, default=str))
    write_holdout_done(args.out / 'holdout.done', result['result'])
    print(json.dumps(result['result'], indent=2, default=str))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--snapshot', type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    for flag in ('--develop', '--freeze', '--holdout'):
        mode.add_argument(flag, action='store_true')
    parser.add_argument('--registry', type=Path, default=HERE / 'program.yaml')
    parser.add_argument('--out', type=Path, default=OUT)
    parser.add_argument('--minutes', type=Path, default=MINUTES)
    args = parser.parse_args()
    program = load_program(args.registry)
    cfg_hash = config_hash(program.base)
    args.out.mkdir(parents=True, exist_ok=True)
    try:
        if args.develop:
            return run_develop(args, program, cfg_hash)
        if args.freeze:
            return run_freeze(args, cfg_hash)
        return run_holdout(args, program, cfg_hash)
    except RunGuardError as refused:
        print(f'refused: {refused}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
