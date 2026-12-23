"""GDELT historical replay (WP6.2; spec §6 历史回放; plan docs/superpowers/plans/2026-12-14-intel-calib.md,
rulings 17-20).

A versioned list of curated past themes (``replay_themes.json``: GDELT keywords, a US basket, polarity) is
replayed day by day: GDELT's daily news share is the only attention input, price confirmation and forward
excess come from daily bars, and stages, scores and calls come from the WP5.1-5.3 functions. Research only:
nothing here writes to Mongo.

``fetch`` caches every theme's GDELT points and writes them to a file; ``urls`` and ``import`` do the same by hand
when GDELT refuses our requests (``replay_manual``); ``run`` replays from that file and bars
read from a Mongo ``ticker_daily_info`` collection (read-only) and writes its results to a directory.
"""
from __future__ import annotations

import argparse
import logging
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path

from pymongo import MongoClient
from pymongo.database import Database

from intel.config import DEFAULTS
from intel.config.defaults import IntelSettings
from intel.evaluate.replay_data import (REPLAY_THEMES, Fetched, ReplayPlan, ReplayTheme, fetch_all, fetch_points,
                                        fetch_windows, load_plan, read_points, settings_with_cache, theme_id,
                                        write_points)
from intel.evaluate.replay_manual import import_manual, manual_urls
from intel.evaluate.replay_nodes import Node, NodePool, check_node, load_nodes
from intel.evaluate.replay_report import run_replay, write_outputs
from intel.evaluate.replay_run import BarIndex
from intel.ingest.gdelt import GdeltClient
from intel.scoring.price import load_span

log = logging.getLogger(__name__)

NODE_STATE = 'nodes-state.json'

__all__ = ['Fetched', 'ReplayPlan', 'ReplayTheme', 'fetch_all', 'fetch_points', 'fetch_windows', 'load_plan',
           'main', 'replay_bars', 'settings_with_cache', 'theme_id']


def _fetch(args: argparse.Namespace) -> int:
    plan = load_plan(args.themes)
    settings = settings_with_cache(args.cache, min_interval_s=args.min_interval, window_days=args.window_days)
    nodes = load_nodes(args.nodes) if args.nodes else [Node(name='here')]
    pool = NodePool(nodes, Path(args.cache) / NODE_STATE, settings, until=args.until)
    got = fetch_all(GdeltClient(settings, session=pool), plan, settings, until=args.until)
    log.info('fetched %d themes; missing %s', len(got.points), got.missing)
    if args.out:
        write_points(args.out, got)
    return 1 if got.missing else 0


def _check_nodes(args: argparse.Namespace) -> int:
    answers = {node.name: check_node(node, DEFAULTS.gdelt_client.base_url) for node in load_nodes(args.nodes)}
    for name, answer in answers.items():
        log.info('%s: %s', name, answer)
    return 0 if set(answers.values()) == {'ok'} else 1


def _urls(args: argparse.Namespace) -> int:
    urls = manual_urls(load_plan(args.themes), args.cache)
    Path(args.out).write_text(''.join(f'{key}\t{url}\n' for key, url in urls.items()))
    log.info('%d themes to save by hand; their URLs are in %s', len(urls), args.out)
    return 0


def _import(args: argparse.Namespace) -> int:
    got = import_manual(load_plan(args.themes), args.saved, args.cache)
    for name, reason in got.refused.items():
        log.warning('%s.json not imported: %s', name, reason)
    log.info('%d themes ready; missing %s', len(got.fetched.points), got.fetched.missing)
    write_points(args.out, got.fetched)
    return 1 if got.fetched.missing or got.refused else 0


BAR_LEAD_DAYS = 120
BAR_TAIL_DAYS = 60


def replay_bars(db: Database, plan: ReplayPlan, settings: IntelSettings) -> BarIndex:
    """Every theme symbol's and the benchmark's bars from ``BAR_LEAD_DAYS`` before ``fetch_start`` (price
    confirmation history) to ``BAR_TAIL_DAYS`` after ``end`` (forward horizons); read-only."""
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
    write_outputs(args.out, result)
    log.info('replayed %d themes over %d sessions; missing %s', len(result.themes), result.trade_dates,
             result.missing)
    return 0


def _utc(text: str) -> datetime:
    """An ISO time (naive: already UTC) as naive UTC."""
    value = datetime.fromisoformat(text)
    return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value


def _spacing(text: str) -> float:
    value = float(text)
    if value < DEFAULTS.gdelt.min_interval_s:
        raise argparse.ArgumentTypeError(f'at least {DEFAULTS.gdelt.min_interval_s} s')
    return value


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog='python -m intel.evaluate.replay', description=__doc__.split('\n')[0])
    sub = parser.add_subparsers(dest='command', required=True)
    fetch = sub.add_parser('fetch', help='fetch (and cache) every theme\'s GDELT daily points')
    fetch.add_argument('--themes', default=str(REPLAY_THEMES))
    fetch.add_argument('--cache', required=True, help='GDELT disk cache directory')
    fetch.add_argument('--min-interval', type=_spacing, help='seconds between GDELT requests (>= the default)')
    fetch.add_argument('--out', help='write the fetched points to this JSON file')
    fetch.add_argument('--until', type=_utc, help='stop when a cool-off would end after this ISO time')
    fetch.add_argument('--nodes', help='JSON list of machines to send from: [{"name": "v1", "ssh": "user@host"}]')
    fetch.add_argument('--window-days', type=int, help='longest span of one request')
    fetch.set_defaults(run=_fetch)
    check = sub.add_parser('check-nodes', help='test ssh, python3 and the route to GDELT; sends no GDELT request')
    check.add_argument('--nodes', required=True)
    check.set_defaults(run=_check_nodes)
    urls = sub.add_parser('urls', help='list the URL to open by hand for each theme the cache lacks; sends nothing')
    urls.add_argument('--themes', default=str(REPLAY_THEMES))
    urls.add_argument('--cache', required=True, help='GDELT disk cache directory')
    urls.add_argument('--out', required=True, help='write lines of theme<TAB>URL to this file')
    urls.set_defaults(run=_urls)
    saved = sub.add_parser('import', help='put answers saved by hand into the cache and write the points')
    saved.add_argument('--themes', default=str(REPLAY_THEMES))
    saved.add_argument('--saved', required=True, help='directory of the saved <theme>.json files')
    saved.add_argument('--cache', required=True, help='GDELT disk cache directory')
    saved.add_argument('--out', required=True, help='write the points of every cached theme to this JSON file')
    saved.set_defaults(run=_import)
    run = sub.add_parser('run', help='replay from fetched points and daily bars; write the results')
    run.add_argument('--themes', default=str(REPLAY_THEMES))
    run.add_argument('--points', required=True, help='JSON file written by fetch --out')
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
