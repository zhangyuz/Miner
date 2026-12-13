"""Recreate the Qdrant collections from Mongo (spec §5.2): ``python -m intel.store.rebuild_vectors --yes``.

Steps: drop and create ``intel_items``/``intel_themes``; mark every item pending (``embedded_at``
null); embed the backlog round by round; set each non-merged theme's centroid to the normalised
mean of its items from the ``EmbedCfg.centroid_days`` before its ``last_active`` (all its items if
that window is empty). If embedding fails midway the items stay pending, so the regular embed task
finishes the job. Seed centroids are not stored in Mongo and cannot be recovered; theme assignment
(WP4.1) owns centroid updates from then on.
"""
from __future__ import annotations

import argparse
import logging
import math
import sys
from datetime import timedelta

from pymongo.database import Database

from intel.config.defaults import IntelSettings
from intel.contracts import Item, RoundResult, Theme, ThemeStatus
from intel.process.embed import Embedder, embed_pending
from intel.store import find, set_fields
from intel.store.vectors import VectorStore

log = logging.getLogger(__name__)


def _mark_all_pending(db: Database, page: int) -> int:
    """Set ``embedded_at`` null on every item, a page at a time (marked items leave the filter)."""
    count = 0
    while batch := find(db, Item, {'embedded_at': {'$ne': None}}, limit=page):
        for item in batch:
            set_fields(db, Item, {'item_id': item.item_id}, embedded_at=None)
        count += len(batch)
    return count


def _centroid(vecs: list[list[float]]) -> list[float] | None:
    if not vecs:
        return None
    mean = [sum(col) / len(vecs) for col in zip(*vecs)]
    norm = math.sqrt(sum(v * v for v in mean))
    return [v / norm for v in mean] if norm else None


def rebuild_themes(db: Database, settings: IntelSettings, vectors: VectorStore) -> int:
    """Centroid per non-merged theme from its item vectors. Returns the number written."""
    written = 0
    for theme in find(db, Theme, {'status': {'$ne': ThemeStatus.MERGED.value}}):
        since = theme.last_active - timedelta(days=settings.embed.centroid_days)
        vecs = [v for _, _, v in vectors.scroll_items(theme_id=theme.theme_id, since=since,
                                                       with_vectors=True)]
        if not vecs:
            vecs = [v for _, _, v in vectors.scroll_items(theme_id=theme.theme_id,
                                                           with_vectors=True)]
        centroid = _centroid(vecs)
        if centroid is None:
            log.warning('theme %s has no embedded items; no centroid written', theme.theme_id)
            continue
        vectors.upsert_theme(theme.theme_id, centroid=centroid, seed=centroid, status=theme.status,
                             last_active=theme.last_active)
        written += 1
    return written


def rebuild(db: Database, settings: IntelSettings, embedder: Embedder,
            vectors: VectorStore) -> RoundResult:
    result = RoundResult()
    vectors.recreate_collections()
    _mark_all_pending(db, settings.embed.max_per_round)
    while find(db, Item, {'embedded_at': None}, limit=1):
        res = embed_pending(db, settings, embedder, vectors)
        result.saved += res.saved
        if not res.ok:
            for err in res.errors:
                result.fail(err)
            return result
        log.info('rebuild: %d items embedded so far', result.saved)
    themes = rebuild_themes(db, settings, vectors)
    log.info('rebuild: %d items, %d theme centroids', result.saved, themes)
    return result


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog='python -m intel.store.rebuild_vectors', description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--yes', action='store_true', help='really drop and rebuild both collections')
    ap.add_argument('--qdrant-url', help='override EmbedCfg.qdrant_url (e.g. from the host)')
    args = ap.parse_args(argv)
    if not args.yes:
        print('refusing to drop the Qdrant collections without --yes', file=sys.stderr)
        return 2
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')

    from detonator import make_db_connection
    from intel.config import load_settings
    from intel.process.embed import FastEmbedder
    from intel.store import ensure_indexes, intel_db

    make_db_connection()
    db = intel_db()
    ensure_indexes(db)
    settings = load_settings(db)
    cfg = settings.embed
    vectors = VectorStore.connect(args.qdrant_url or cfg.qdrant_url, cfg.dim, cfg.qdrant_timeout_s)
    result = rebuild(db, settings, FastEmbedder(cfg), vectors)
    for err in result.errors:
        log.error('%s', err)
    print(f'rebuilt: {result.saved} items embedded, ok={result.ok}')
    return 0 if result.ok else 1


if __name__ == '__main__':
    sys.exit(main())
