"""Story clustering: every embedded item joins the story (one event, at most 48 h wide) it belongs to
(spec §2, §9.3 step 1; plan docs/superpowers/plans/2026-12-13-intel-wp3.1.md).

``cluster_pending`` takes the backlog (``embedded_at`` and ``linked_at`` set, so story tickers include
the linked ones; ``clustered_at`` null; oldest first, at most ``StoryClusterCfg.max_per_round``).
Per item:

- an X retweet whose original already has a story joins that story (no vector needed) when the
  story stays within ``story.window_hours`` with it; a later retweet takes the vector path;
- otherwise the item's stored vector searches the nearest already-clustered items within
  ``story.window_hours`` either side, at or above ``embed.same_story_threshold`` (item-to-item, the
  scale the WP2.1 spike calibrated). Candidate stories are tried best hit first; one is accepted when
  joining keeps its span within the window and the item's cosine to the story's normalised centroid
  is at least ``StoryClusterCfg.centroid_min`` (anti-chaining: an item that resembles one member but
  not the story's bulk founds its own story). No accepted candidate: a new story whose id is derived
  from the founding item (``story_id_for``);
- an item with no vector (blank text) is marked clustered without a story.

Writes per item, in this order: ``Item.story_id`` (the decision's commit point: a replay keeps it) →
the story's stats, recomputed from its members (never incremented) → Qdrant payload ``story_id`` →
``Item.clustered_at``. A crash anywhere replays to the same state: no double counts, no duplicate
stories. Story fields owned by later stages (breaking, title, themes) are never written here.

Single writer: one ``cluster_pending`` at a time (the enrich chain on the ``intel_process`` queue,
concurrency 1). Decisions read a per-round in-memory view of the stories they touch (members, vectors
for centroids); stats are always recomputed from the members in Mongo at write time.
"""
from __future__ import annotations

import hashlib
import logging
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import numpy as np
from pymongo.database import Database

from intel.config.defaults import IntelSettings
from intel.contracts import Item, ItemKind, RoundResult, SourceKind, Story, utcnow
from intel.process.embed import item_text, rebuild_running
from intel.store import find, get, insert_new, set_fields
from intel.store.vectors import VectorStore

log = logging.getLogger(__name__)

_KIND_BY_PREFIX = {'xlist': SourceKind.X_LIST, 'x': SourceKind.X_ACCOUNT,
                   'yt': SourceKind.YOUTUBE, 'rss': SourceKind.RSS, 'gdelt': SourceKind.GDELT}
_KIND_BY_ITEM = {ItemKind.TWEET: SourceKind.X_ACCOUNT, ItemKind.VIDEO: SourceKind.YOUTUBE,
                 ItemKind.NEWS: SourceKind.RSS}
_KIND_ORDER = list(SourceKind)

# Skip notes are fixed strings: health mails each distinct note once, so ids go to the log only.
NO_VECTOR_NOTE = 'stories: embedded items without a vector (no story)'
REBUILD_NOTE = 'stories: vector rebuild in progress; clustering skipped'


# ---------------------------------------------------------------- members and stats

def author_key(item: Item) -> str:
    """Who posted ``item``, for distinct-author counts: the lower-cased author, else the source key
    (a feed without bylines counts as one author)."""
    return item.author.strip().lower() or item.source_key


def source_kind(item: Item) -> SourceKind:
    """Source type from the ``source_key`` prefix (``Source.key`` convention), else from the kind."""
    prefix = item.source_key.split(':', 1)[0]
    return _KIND_BY_PREFIX.get(prefix) or _KIND_BY_ITEM[ItemKind(item.kind)]


def story_id_for(item_id: str) -> str:
    """The id of the story ``item_id`` founds: deterministic, so a replay or re-cluster reuses it."""
    return 'st_' + hashlib.sha1(('intel:story:' + item_id).encode()).hexdigest()[:12]


@dataclass(frozen=True)
class Member:
    """What story stats and the breaking rule (WP3.2) read of a member item."""
    item_id: str
    author: str                       # author_key(item)
    source_kind: str
    published_at: datetime
    tickers: tuple[str, ...] = ()
    retweet_of: str | None = None     # item id of the retweeted original


def member(item: Item) -> Member:
    return Member(item.item_id, author_key(item), source_kind(item).value, item.published_at,
                  tuple(item.tickers), item.retweeted_id)


def story_members(db: Database, story_id: str) -> list[Member]:
    """The story's members from Mongo, oldest first."""
    items = find(db, Item, {'story_id': story_id}, sort=[('published_at', 1), ('item_id', 1)])
    return [member(i) for i in items]


def authors_between(members: Iterable[Member], start: datetime, end: datetime, *,
                    independent_only: bool = True) -> set[str]:
    """Distinct authors of members published in ``[start, end)``. ``independent_only`` (default)
    leaves retweets out: for the breaking rule a retweet is not an independent report."""
    return {m.author for m in members if start <= m.published_at < end
            and not (independent_only and m.retweet_of)}


def peak_authors(members: Sequence[Member], minutes: int, *,
                 independent_only: bool = True) -> int:
    """Most distinct authors within any ``minutes``-wide window ``[t, t + minutes)``;
    retweets left out unless ``independent_only`` is False."""
    ordered = sorted((m for m in members if not (independent_only and m.retweet_of)),
                     key=lambda m: m.published_at)
    width = timedelta(minutes=minutes)
    counts: Counter[str] = Counter()
    best = lo = 0
    for m in ordered:
        counts[m.author] += 1
        while ordered[lo].published_at <= m.published_at - width:
            counts[ordered[lo].author] -= 1
            if not counts[ordered[lo].author]:
                del counts[ordered[lo].author]
            lo += 1
        best = max(best, len(counts))
    return best


def story_stats(members: Iterable[Member]) -> dict:
    """The stat fields of a story with these members (at least one)."""
    ms = list(members)
    if not ms:
        raise ValueError('a story needs at least one member')
    kinds = {m.source_kind for m in ms}
    return {'item_count': len(ms),
            'author_count': len({m.author for m in ms}),
            'source_kinds': [k.value for k in _KIND_ORDER if k.value in kinds],
            'first_seen': min(m.published_at for m in ms),
            'last_seen': max(m.published_at for m in ms),
            'tickers': sorted({t for m in ms for t in m.tickers})}


def write_story(db: Database, story_id: str, members: Iterable[Member]) -> None:
    """Create the story or set its stat fields to those of ``members``; other fields are kept."""
    stats = story_stats(members)
    if not insert_new(db, [Story(story_id=story_id, **stats)]):
        set_fields(db, Story, {'story_id': story_id}, **stats)


def refresh_story(db: Database, story_id: str) -> Story | None:
    """Recompute a story's stats from Mongo (e.g. after its items' tickers changed). None if it has
    no members."""
    members = story_members(db, story_id)
    if not members:
        return None
    write_story(db, story_id, members)
    return get(db, Story, story_id=story_id)


# ---------------------------------------------------------------- round

@dataclass
class ClusterResult(RoundResult):
    """``saved`` = items given a story. ``touched``: stories changed this round (first-touch order),
    ``created``: those founded this round. WP3.2 checks ``touched`` for the breaking rule."""
    touched: list[str] = field(default_factory=list)
    created: list[str] = field(default_factory=list)


def _unit(vec: Sequence[float]) -> np.ndarray:
    arr = np.asarray(vec, dtype=float)
    norm = float(np.linalg.norm(arr))
    return arr / norm if norm else arr


class _StoryState:
    """One story within a round: its members and their vectors (loaded once, updated in memory)."""

    def __init__(self, members: list[Member], vecs: dict[str, np.ndarray]):
        self.members = {m.item_id: m for m in members}
        self.vecs = vecs

    def add(self, m: Member, vec: np.ndarray | None) -> None:
        self.members[m.item_id] = m
        if vec is not None:
            self.vecs[m.item_id] = vec

    @property
    def first_seen(self) -> datetime:
        return min(m.published_at for m in self.members.values())

    @property
    def last_seen(self) -> datetime:
        return max(m.published_at for m in self.members.values())

    def centroid(self) -> np.ndarray | None:
        """Normalised mean of distinct members' vectors (a retweet of a member is a duplicate)."""
        ids = [i for i, m in self.members.items()
               if i in self.vecs and m.retweet_of not in self.members]
        if not ids:
            return None
        return _unit(np.sum([self.vecs[i] for i in ids], axis=0))


class _Round:

    def __init__(self, db: Database, settings: IntelSettings, vectors: VectorStore,
                 result: ClusterResult):
        self.db, self.settings, self.vectors, self.result = db, settings, vectors, result
        self.window = timedelta(hours=settings.story.window_hours)
        self.states: dict[str, _StoryState] = {}
        self.no_vector: list[str] = []        # embedded, non-blank, but no point in Qdrant

    def state(self, story_id: str) -> _StoryState:
        if story_id not in self.states:
            members = story_members(self.db, story_id)
            member_ids = {m.item_id for m in members}
            ids = [m.item_id for m in members if m.retweet_of not in member_ids]  # no duplicates
            vecs = {k: _unit(v) for k, v in self.vectors.item_vectors(ids).items()} if ids else {}
            self.states[story_id] = _StoryState(members, vecs)
        return self.states[story_id]

    def _retweet_story(self, item: Item) -> str | None:
        if not item.retweeted_id:
            return None
        original = get(self.db, Item, item_id=item.retweeted_id)
        if original is None or original.story_id is None:
            return None
        return original.story_id if self._fits(original.story_id, item) else None

    def _fits(self, story_id: str, item: Item) -> bool:
        """The story has members and stays within the window with ``item`` in it."""
        st = self.state(story_id)
        if not st.members:                    # stale payload: no member in Mongo
            return False
        t = item.published_at
        return max(st.last_seen, t) - min(st.first_seen, t) <= self.window

    def _accepts(self, story_id: str, item: Item, vec: np.ndarray) -> bool:
        if not self._fits(story_id, item):
            return False
        st = self.state(story_id)
        centroid = st.centroid()
        return centroid is not None and \
            float(centroid @ vec) >= self.settings.stories.centroid_min

    def decide(self, item: Item, vec: np.ndarray | None) -> str | None:
        """The story ``item`` belongs to; None when it has no vector and no retweeted story."""
        story_id = self._retweet_story(item)
        if story_id is not None:
            return story_id
        if vec is None:
            return None
        t = item.published_at
        hits = self.vectors.search_items(
            vec.tolist(), limit=self.settings.stories.search_limit, since=t - self.window,
            until=t + self.window, with_story=True, exclude_ids=[item.item_id],
            score_threshold=self.settings.embed.same_story_threshold)
        tried: set[str] = set()
        for hit in hits:
            sid = hit.payload.get('story_id')
            if not sid or sid in tried:
                continue
            tried.add(sid)
            if self._accepts(sid, item, vec):
                return sid
        return story_id_for(item.item_id)

    def cluster(self, item: Item, vec: np.ndarray | None) -> None:
        key = {'item_id': item.item_id}
        story_id = item.story_id or self.decide(item, vec)       # a replay keeps its decision
        if story_id is None:
            if item_text(item, self.settings.embed):
                self.no_vector.append(item.item_id)
            set_fields(self.db, Item, key, clustered_at=utcnow())
            return
        if item.story_id is None:
            set_fields(self.db, Item, key, story_id=story_id)
            item = item.model_copy(update={'story_id': story_id})
        st = self.state(story_id)
        st.add(member(item), vec)
        write_story(self.db, story_id, story_members(self.db, story_id))   # Mongo is the truth
        self.vectors.set_item_payload([item.item_id], story_id=story_id)
        set_fields(self.db, Item, key, clustered_at=utcnow())
        self.result.saved += 1
        if story_id not in self.result.touched:
            self.result.touched.append(story_id)
            if story_id == story_id_for(item.item_id):
                self.result.created.append(story_id)


def cluster_pending(db: Database, settings: IntelSettings, vectors: VectorStore) -> ClusterResult:
    """One round over the clustering backlog, oldest first; stops at the first failing item (it and
    the rest stay pending). Skipped while ``rebuild_vectors`` holds its lease (payloads written
    during a rebuild would be lost at the swap)."""
    result = ClusterResult()
    if rebuild_running(db, settings):
        result.skip(REBUILD_NOTE)
        return result
    items = find(db, Item, {'embedded_at': {'$ne': None}, 'linked_at': {'$ne': None},
                            'clustered_at': None},
                 sort=[('published_at', 1), ('item_id', 1)],
                 limit=settings.stories.max_per_round)
    if not items:
        return result
    rnd = _Round(db, settings, vectors, result)
    try:
        vecs = {k: _unit(v) for k, v in vectors.item_vectors([i.item_id for i in items]).items()}
    except Exception as exc:  # pylint: disable=broad-exception-caught
        result.fail(f'read vectors: {type(exc).__name__}: {exc}')
        return result
    for item in items:
        try:
            rnd.cluster(item, vecs.get(item.item_id))
        except Exception as exc:  # pylint: disable=broad-exception-caught
            result.fail(f'cluster {item.item_id}: {type(exc).__name__}: {exc}')
            break
    if rnd.no_vector:
        log.warning('%d embedded items have no vector in Qdrant; clustered without a story: %s',
                    len(rnd.no_vector), ', '.join(rnd.no_vector))
        result.skip(NO_VECTOR_NOTE)
    return result
