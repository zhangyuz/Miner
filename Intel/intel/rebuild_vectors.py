"""Rebuilds the Qdrant index from Mongo in new collections and switches the aliases at the end; Deploy/intel/README.md
says how to run it. Stop the process worker first: the model needs about 1 GB, and payloads that the stages write
meanwhile are lost.
"""
from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime

from pymongo.database import Database

from intel.contracts import Item, RoundResult, Theme, ThemeStatus, utcnow
from intel.process.embed import (BATCH_SIZE, MAX_PER_ROUND, Embedder, FastEmbedder, claim_rebuild_lease,
                                 set_rebuild_lease, write_vectors)
from intel.store import connect_for_command, find
from intel.store.vectors import VectorStore
from intel.themes.vectors import write_theme_vectors

log = logging.getLogger(__name__)


def _embed_all(db: Database, embedder: Embedder, staging: VectorStore, since: datetime | None = None) -> int:
    written, after = 0, (datetime.min, '')
    while items := find(db, Item, {
            'embedded_at': {'$gte': since} if since else {'$ne': None},
            '$or': [{'published_at': {'$gt': after[0]}}, {'published_at': after[0], 'item_id': {'$gt': after[1]}}]},
            sort=[('published_at', 1), ('item_id', 1)], limit=MAX_PER_ROUND):
        for start in range(0, len(items), BATCH_SIZE):
            written += write_vectors(embedder, staging, items[start:start + BATCH_SIZE])
        after = (items[-1].published_at, items[-1].item_id)
        set_rebuild_lease(db, utcnow())
        log.info('rebuild: %d item points written', written)
    return written


def _rebuild_themes(db: Database, store: VectorStore) -> int:
    themes = find(db, Theme, {'status': {'$ne': ThemeStatus.MERGED.value}})
    without_items = [t.theme_id for t in themes if not write_theme_vectors(db, store, t)]
    if without_items:
        log.warning('themes without an embedded item, no theme vectors written: %s', ', '.join(without_items))
    return len(themes) - len(without_items)


def rebuild(db: Database, embedder: Embedder, live: VectorStore) -> RoundResult:
    result, started = RoundResult(), utcnow()
    if not claim_rebuild_lease(db):
        result.fail('another vector rebuild holds the lease (intel_state vectors_rebuild)')
        return result
    staging = live.staging()
    try:
        staging.ensure_collections()
        saved = _embed_all(db, embedder, staging) + _embed_all(db, embedder, staging, started)
        themes = _rebuild_themes(db, staging)
        live.swap_in(staging)
        result.saved = saved
        log.info('rebuild: switched to %s (%d item points, %d themes)', staging.items, saved, themes)
    except Exception as exc:  # pylint: disable=broad-exception-caught
        result.fail(f'rebuild failed: {type(exc).__name__}: {exc}')
        if live.is_served_by(staging):
            result.fail('but the new index is live')
        else:
            staging.drop_collections()
    finally:
        set_rebuild_lease(db, None)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog='python -m intel.rebuild_vectors', description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--yes', action='store_true', required=True, help='really build and switch to a new index')
    parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    result = rebuild(connect_for_command(), FastEmbedder(), VectorStore.connect())
    for error in result.errors:
        log.error('%s', error)
    print(f'rebuilt: {result.saved} item points, ok={result.ok}')
    return 0 if result.ok else 1


if __name__ == '__main__':
    sys.exit(main())
