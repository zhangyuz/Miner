from __future__ import annotations

import argparse
import logging
from collections.abc import Sequence
from datetime import datetime, timedelta
from pathlib import Path

from pymongo import MongoClient
from pymongo.database import Database

from intel.config import DEFAULTS
from intel.config.defaults import IntelSettings
from intel.contracts import utcnow
from intel.evaluate.replay_articles import (AlreadyRunning, ArticleFiles, Refused, article_points, count_days,
                                            matcher_for, only_run)
from intel.evaluate.replay_data import REPLAY_THEMES, ReplayPlan, load_plan, read_points, write_points
from intel.evaluate.replay_report import run_replay, write_outputs
from intel.evaluate.replay_run import BarIndex
from intel.scoring.price import load_span

log = logging.getLogger(__name__)


ARTICLE_LIST_LAG = timedelta(hours=1)
REFUSED_EXIT = 3


def _articles(args: argparse.Namespace) -> int:
    plan, raw, counts = load_plan(args.themes), Path(args.raw), Path(args.counts)
    if not raw.is_dir():
        log.error('%s is not a directory; is the disk connected?', raw)
        return 1
    if utcnow() < datetime(plan.end.year, plan.end.month, plan.end.day) + ARTICLE_LIST_LAG:
        log.error('the plan ends %s and its last day is not complete yet', plan.end)
        return 1
    matcher = matcher_for(plan, DEFAULTS)
    try:
        with only_run(raw):
            left = count_days(plan, matcher, ArticleFiles(raw, args.connections, args.keep), counts, args.workers)
        if left:
            log.error('%d days are not counted (%s to %s); run it again', len(left), min(left), max(left))
            return 1
        write_points(args.out, article_points(plan, matcher, counts, wide=args.wide))
    except AlreadyRunning as exc:
        log.error('%s', exc)
        return 1
    except Refused as exc:
        log.error('GDELT refused a file, stopped: %s', exc)
        return REFUSED_EXIT
    except OSError as exc:
        log.error('stopped, is a disk full or disconnected? The counted days are kept: %s', exc)
        return 1
    log.info('points of %d themes are in %s', len(plan.themes), args.out)
    return 0


BAR_LEAD_DAYS = 120
BAR_TAIL_DAYS = 60


def replay_bars(db: Database, plan: ReplayPlan, settings: IntelSettings) -> BarIndex:
    symbols = {s for t in plan.themes for s in t.basket} | {settings.price.benchmark}
    first = (plan.fetch_start - timedelta(days=BAR_LEAD_DAYS)).strftime('%Y%m%d')
    last = (plan.end + timedelta(days=BAR_TAIL_DAYS)).strftime('%Y%m%d')
    return BarIndex(load_span(db, symbols, first, last))


def _run(args: argparse.Namespace) -> int:
    plan = load_plan(args.themes)
    fetched = read_points(args.points)
    with MongoClient(args.bars_uri, serverSelectionTimeoutMS=5000) as client:
        bars = replay_bars(client[args.bars_db], plan, DEFAULTS)
    result = run_replay(plan, fetched.points, bars, DEFAULTS)
    write_outputs(args.out, result, fetched.source)
    log.info('replayed %d themes over %d sessions, points from %s; missing %s', len(result.themes), result.trade_dates,
             fetched.source, result.missing)
    for direction, keys in result.quiet.items():
        if keys:
            log.warning('too few articles for a %s call: %s', direction, ', '.join(keys))
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog='python -m intel.evaluate.replay',
                                     description='Replay the theme calls on past sessions.')
    sub = parser.add_subparsers(dest='command', required=True)
    articles = sub.add_parser('articles', help='count every theme in GDELT\'s Article List files; resumes')
    articles.add_argument('--themes', default=str(REPLAY_THEMES))
    articles.add_argument('--raw', required=True, help='existing directory for the downloaded days (~150 MB each)')
    articles.add_argument('--counts', required=True, help='directory of the counted days')
    articles.add_argument('--out', required=True, help='write the points to this JSON file once every day is counted')
    articles.add_argument('--keep', action='store_true', help='keep the downloaded days (~180 GB for the whole plan)')
    articles.add_argument('--wide', action='store_true', help='count the dropped keywords too')
    articles.add_argument('--workers', type=int, choices=range(1, 5), default=2, help='days counted at a time')
    articles.add_argument('--connections', type=int, choices=range(1, 9), default=8, help='downloads at a time')
    articles.set_defaults(run=_articles)
    run = sub.add_parser('run', help='replay from fetched points and daily bars; write the results')
    run.add_argument('--themes', default=str(REPLAY_THEMES))
    run.add_argument('--points', required=True, help='JSON file written by articles')
    run.add_argument('--bars-uri', required=True, help='Mongo URI holding ticker_daily_info (read only)')
    run.add_argument('--bars-db', required=True)
    run.add_argument('--out', required=True, help='output directory')
    run.set_defaults(run=_run)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    args = _parser().parse_args(argv)
    return args.run(args)


if __name__ == '__main__':
    raise SystemExit(main())
