"""Rebuild the Qdrant index from Mongo (spec §5.2): ``python -m intel.store.rebuild_vectors --yes``.

Where to run it: the rebuild loads the embedding model (about 1 GB resident). It must not run
beside a live process worker that holds the model in the same 3 GB container. Stop the process
worker first, or run it in a one-off container (see Deploy/intel/README.md):
``docker compose --env-file "$MINER_ENV" --profile intel run --rm --no-deps --entrypoint python
intel -m intel.store.rebuild_vectors --yes`` (``--entrypoint python``: the entry script would
otherwise start workers and beat).

How it stays safe:
- **Live index untouched until complete.** Everything is built into new versioned collections
  (``intel_items_<version>``, ``intel_themes_<version>``). One atomic alias update then points
  ``intel_items``/``intel_themes`` at them, and the old collections are deleted after the switch.
  On failure the new collections are dropped and the live index is unchanged. The live index may be missing or
  hold another vector size (a model change): only the new collections have to fit the configured one.
- **Mongo is never rewritten.** Invariant: every item whose ``embedded_at`` is set has a point in
  the live index. The rebuild embeds exactly those items (plus, in a catch-up pass, any marked
  while it ran), so the invariant holds before and after the swap. Pending items stay pending and
  the regular embed task embeds them into the new index afterwards.
- **One rebuild at a time, no concurrent embedding.** A lease in ``intel_state``
  (``vectors_rebuild``) is claimed first, renewed per page and released at the end (also on
  failure). ``embed_pending`` skips its rounds while the lease is held. Story and theme stages
  that write payloads (``set_item_payload``/``update_theme``) should be stopped too: changes they
  make to the old index during the rebuild are not copied.
- **Theme vectors are recomputed (spec §9.2, §5.2).** Each non-merged theme gets a ``seed``: the
  normalised mean of its stories' mean vectors (equal weight per story, primary theme only) over
  stories with ``first_seen`` in the ``centroid_days`` after the theme's ``first_seen``; and a
  ``centroid``: normalise(``theme_assign.seed_weight`` x seed + the sum of the story means with
  ``last_seen`` in the ``centroid_days`` before its ``last_active``), the same rule theme assignment
  applies (``theme_vectors``). Either window falls back to all of the theme's stories when empty.
  A theme without embedded items gets no point.

The CLI prints the Mongo database and Qdrant URL it will use, with counts, before doing anything.
Outside ``RUNTIME_ENV=PROD`` it refuses Mongo port 27017 (the production server on the host)
unless ``MONGO_HOST`` or ``MONGO_PORT`` is set explicitly.
"""
from __future__ import annotations

import argparse
import logging
import math
import os
import sys
from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime, timedelta

from pymongo.database import Database

from intel.config.defaults import IntelSettings
from intel.contracts import Item, RoundResult, Story, Theme, ThemeStatus, utcnow
from intel.process.embed import (Embedder, claim_rebuild_lease, release_rebuild_lease,
                                 renew_rebuild_lease, write_vectors)
from intel.store import SPECS, find
from intel.store.vectors import VectorStore

log = logging.getLogger(__name__)


def _mean(vecs: Sequence[Sequence[float]]) -> list[float] | None:
    """Normalised mean, or None when there is nothing (or it cancels out)."""
    if not vecs:
        return None
    mean = [sum(col) / len(vecs) for col in zip(*vecs)]
    norm = math.sqrt(sum(v * v for v in mean))
    return [v / norm for v in mean] if norm else None


def _embed_all(db: Database, settings: IntelSettings, embedder: Embedder, staging: VectorStore,
               extra: dict | None = None) -> int:
    """Embed every item marked embedded (and matching ``extra``) into ``staging``, page by page in
    (published_at, item_id) order, renewing the lease per page. Returns points written."""
    page = settings.embed.max_per_round
    written = 0
    after: tuple[datetime, str] | None = None
    while True:
        flt: dict = {'embedded_at': {'$ne': None}, **(extra or {})}
        if after is not None:
            flt['$or'] = [{'published_at': {'$gt': after[0]}},
                          {'published_at': after[0], 'item_id': {'$gt': after[1]}}]
        items = find(db, Item, flt, sort=[('published_at', 1), ('item_id', 1)], limit=page)
        if not items:
            return written
        for start in range(0, len(items), settings.embed.batch_size):
            written += write_vectors(db, settings.embed, embedder, staging,
                                     items[start:start + settings.embed.batch_size])
        after = (items[-1].published_at, items[-1].item_id)
        renew_rebuild_lease(db)
        log.info('rebuild: %d item points written', written)


def _story_means(store: VectorStore, theme_id: str, stories: dict[str, Story]
                 ) -> dict[str, list[float]]:
    """Normalised mean item vector per story of ``stories`` (the theme's primary stories)."""
    by_story: dict[str, list[list[float]]] = defaultdict(list)
    for _, payload, vec in store.scroll_items(theme_id=theme_id, with_vectors=True):
        if payload.get('story_id') in stories and vec is not None:
            by_story[payload['story_id']].append(vec)
    return {sid: m for sid, vecs in by_story.items() if (m := _mean(vecs)) is not None}


def theme_vectors(theme: Theme, stories: dict[str, Story], means: dict[str, list[float]],
                  days: int, *, seed_weight: float = 0.0, seed: Sequence[float] | None = None
                  ) -> tuple[list[float] | None, list[float] | None] | None:
    """(centroid, seed) of one theme from its stories' mean vectors; None without stories or seed.

    ``seed``: the given one (theme assignment passes the stored seed), else the normalised mean of the
    early stories. ``centroid`` = normalise(``seed_weight`` x seed + the sum of the recent story means):
    anchored to the seed so it moves in small steps (spec §9.3); ``seed_weight`` 0 = their plain mean.
    Shared by the rebuild and ``intel.themes.assign`` so both compute the same centroid."""
    if seed is not None:
        seed = _mean([list(seed)])
    if not means:
        return None if seed is None else (seed, seed)
    window = timedelta(days=days)
    recent = [m for sid, m in means.items()
              if stories[sid].last_seen >= theme.last_active - window]
    early = [m for sid, m in means.items()
             if stories[sid].first_seen <= theme.first_seen + window]
    every = list(means.values())
    if seed is None:
        seed = _mean(early or every)
    recent = recent or every
    if seed is None or seed_weight <= 0:
        return _mean(recent), seed
    total = [seed_weight * s + sum(col) for s, col in zip(seed, zip(*recent, strict=True), strict=True)]
    return _mean([total]), seed


def rebuild_themes(db: Database, settings: IntelSettings, store: VectorStore) -> int:
    """Write centroid and seed of every non-merged theme into ``store``. Returns the number written."""
    written = 0
    for theme in find(db, Theme, {'status': {'$ne': ThemeStatus.MERGED.value}}):
        stories = {s.story_id: s for s in find(db, Story, {'primary_theme_id': theme.theme_id})}
        vectors = theme_vectors(theme, stories, _story_means(store, theme.theme_id, stories),
                                settings.embed.centroid_days,
                                seed_weight=settings.theme_assign.seed_weight)
        if vectors is None or None in vectors:
            log.warning('theme %s has no embedded items; no theme vectors written', theme.theme_id)
            continue
        store.upsert_theme(theme.theme_id, centroid=vectors[0], seed=vectors[1],
                           status=theme.status, last_active=theme.last_active)
        written += 1
    return written


def rebuild(db: Database, settings: IntelSettings, embedder: Embedder,
            vectors: VectorStore) -> RoundResult:
    """Build a complete new index from Mongo and switch the live aliases to it (module doc). A second
    pass embeds the items an embed round already in flight marked after the first pass saw their page."""
    result = RoundResult()
    if embedder.dim != vectors.dim:
        result.fail(f'embedder gives {embedder.dim}-d vectors, vector store expects {vectors.dim}')
        return result
    if not claim_rebuild_lease(db, settings):
        result.fail('another vector rebuild holds the lease (intel_state vectors_rebuild)')
        return result
    started = utcnow()
    staging = vectors.staging()
    try:
        staging.ensure_collections()
        result.saved = _embed_all(db, settings, embedder, staging)
        embedded_since_start = {'embedded_at': {'$gte': started}}
        result.saved += _embed_all(db, settings, embedder, staging, embedded_since_start)
        themes = rebuild_themes(db, settings, staging)
        vectors.swap_in(staging)
        log.info('rebuild: swapped in %s / %s (%d item points, %d themes)', staging.items,
                 staging.themes, result.saved, themes)
    except Exception as exc:  # pylint: disable=broad-exception-caught
        result.saved = 0
        error = f'{type(exc).__name__}: {exc}'
        try:
            if vectors.is_served_by(staging):
                result.fail(f'the switch reported an error but the new index is live: {error}')
            else:
                result.fail(f'rebuild failed, live index unchanged: {error}')
                staging.drop_collections()
        except Exception as drop_exc:  # pylint: disable=broad-exception-caught
            result.fail(f'{error}; could not check or drop {staging.items}/{staging.themes}: {drop_exc}')
    finally:
        release_rebuild_lease(db)
    return result


def _mongo_target() -> tuple[str, str, int]:
    """Where the environment points, refusing a DEV/TEST run that lands on 27017 by default.
    ``detonator`` is imported here: it is heavy and only the CLI needs it."""
    import detonator
    name, host, port = detonator.resolve_mongo_connection()
    explicit = 'MONGO_HOST' in os.environ or 'MONGO_PORT' in os.environ
    if os.environ.get('RUNTIME_ENV', 'DEV') != 'PROD' and port == 27017 and not explicit:
        raise ValueError('refusing port 27017 outside RUNTIME_ENV=PROD (production server); '
                         'use docker exec/run with the intel image, or set MONGO_HOST/MONGO_PORT')
    return name, host, port


def cli_settings(db):
    """Settings as the workers see them: Mongo overrides plus the container's volume paths."""
    from intel.config import load_settings
    from intel.tasks._env import with_env_paths
    return with_env_paths(load_settings(db))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog='python -m intel.store.rebuild_vectors', description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--yes', action='store_true', help='really build and swap in a new index')
    ap.add_argument('--qdrant-url', help='override the configured Qdrant URL')
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    try:
        name, host, port = _mongo_target()
    except ValueError as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 1
    print(f'rebuild_vectors: mongo {name}@{host}:{port}', file=sys.stderr)
    if not args.yes:
        print('refusing to rebuild without --yes', file=sys.stderr)
        return 2

    from detonator import make_db_connection
    from intel.process.embed import FastEmbedder
    from intel.store import ensure_indexes, intel_db
    from intel.store.vectors import qdrant_url

    make_db_connection()
    db = intel_db()
    ensure_indexes(db)
    settings = cli_settings(db)
    cfg = settings.embed
    url = args.qdrant_url or qdrant_url(cfg.qdrant_url)
    vectors = VectorStore.connect(url, cfg.dim, cfg.qdrant_timeout_s)
    items = db[SPECS[Item].name]
    print(f'rebuild_vectors: qdrant {url}; items {items.count_documents({})} '
          f'({items.count_documents({"embedded_at": {"$ne": None}})} embedded); '
          f'themes {db[SPECS[Theme].name].count_documents({})}; '
          f'live item points {vectors.count_items() if vectors.exists() else 0}; model {cfg.model}', file=sys.stderr)
    result = rebuild(db, settings, FastEmbedder(cfg), vectors)
    for err in result.errors:
        log.error('%s', err)
    print(f'rebuilt: {result.saved} item points, ok={result.ok}')
    return 0 if result.ok else 1


if __name__ == '__main__':
    sys.exit(main())
