from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import timedelta

import numpy as np
from pymongo.database import Database

from intel.contracts import Item, Story, Theme
from intel.store import find
from intel.store.vectors import VectorStore, unit

CENTROID_DAYS = 14
CENTROID_STORIES = 300
STORY_ITEMS = 50
SEED_WEIGHT = 3.0


def members_of(db: Database, stories: Sequence[Story]) -> dict[str, list[Item]]:
    """Each story's newest items, oldest first, without the retweets of another member."""
    members: dict[str, list[Item]] = defaultdict(list)
    for item in find(db, Item, {'story_id': {'$in': [s.story_id for s in stories]}},
                     sort=[('published_at', 1), ('item_id', 1)]):
        members[item.story_id].append(item)
    ids = {sid: {i.item_id for i in items} for sid, items in members.items()}
    return {sid: [i for i in items if i.retweeted_id not in ids[sid]][-STORY_ITEMS:] for sid, items in members.items()}


def story_vectors(members: Mapping[str, Sequence[Item]],
                  item_vectors: Mapping[str, np.ndarray]) -> dict[str, np.ndarray]:
    known = {sid: [item_vectors[i.item_id] for i in items if i.item_id in item_vectors]
             for sid, items in members.items()}
    return {sid: unit(np.mean(vecs, axis=0)) for sid, vecs in known.items() if vecs}


def read_item_vectors(store: VectorStore, members: Mapping[str, Sequence[Item]]) -> dict[str, np.ndarray]:
    return store.item_vectors([i.item_id for items in members.values() for i in items])


def _story_vectors_of(db: Database, store: VectorStore, theme: Theme, period: dict) -> list[np.ndarray]:
    members = members_of(db, find(db, Story, {'primary_theme_id': theme.theme_id, 'merged_into': None, **period},
                                  sort=[('last_seen', -1), ('story_id', 1)], limit=CENTROID_STORIES))
    return list(story_vectors(members, read_item_vectors(store, members)).values())


def write_theme_vectors(db: Database, store: VectorStore, theme: Theme) -> tuple[np.ndarray, np.ndarray] | None:
    """The centroid follows the recent stories but stays anchored to the seed, the first stories of the theme."""
    period = timedelta(days=CENTROID_DAYS)
    recent = _story_vectors_of(db, store, theme, {'last_seen': {'$gte': theme.last_active - period}}) or \
        _story_vectors_of(db, store, theme, {})
    seed = store.theme_vector(theme.theme_id, 'seed')
    if seed is None:
        first = _story_vectors_of(db, store, theme, {'first_seen': {'$lte': theme.first_seen + period}}) or recent
        if not first:
            return None
        seed = np.mean(first, axis=0)
    seed = unit(seed)
    centroid = unit(SEED_WEIGHT * seed + np.sum(recent, axis=0))
    store.upsert_theme(theme.theme_id, centroid=centroid, seed=seed, status=theme.status)
    return centroid, seed
