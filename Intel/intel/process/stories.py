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
  not the story's bulk founds its own story). Every accepted candidate is collected: the oldest
  (``first_seen``, then id) is joined and the others are folded into it while the union stays within
  the window (merge: a mixed-language event often starts as two stories, e.g. zh article vs en tweet
  0.47-0.58). Merged stories keep ``merged_into`` and zero counts and are never candidates again. No
  accepted candidate: a new story whose id is derived from the founding item (``story_id_for``);
- an item with no vector (blank text) is marked clustered without a story.

Writes per item, in this order: ``Item.story_id`` (the decision's commit point: a replay keeps it) →
the story's stats, recomputed from its members (never incremented) → Qdrant payload ``story_id`` →
``Item.clustered_at``. A merge writes ``merged_into`` on the losers first (its commit point), then
the item's ``story_id``, then per loser: Qdrant payloads of its members → their ``story_id`` → the
survivor's stats → the loser's zero counts; each round first finishes any fold a crash left
(``merged_into`` set, counts above zero). A crash anywhere replays to the same state: no double
counts, no duplicate stories. Story fields owned by later stages (breaking, title, themes) are never written here.

Single writer: one ``cluster_pending`` at a time (the enrich chain on the ``intel_process`` queue,
concurrency 1). Decisions read a per-round in-memory view of the stories they touch (members, vectors
for centroids); stats are always recomputed from the members in Mongo at write time.

Skip notes (``*_NOTE``) are fixed strings: health mails each distinct note once, so ids go to the log only.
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

NO_VECTOR_NOTE = 'stories: embedded items without a vector; embedding them again'
VECTOR_LOST_NOTE = 'stories: items lost their vector again and again and get no story; see the log'
REBUILD_NOTE = 'stories: vector rebuild in progress; clustering skipped'


def author_key(item: Item) -> str:
    """Who posted ``item``, for distinct-author counts: the lower-cased author, else the source key
    (a feed without bylines counts as one author)."""
    return item.author.strip().lower() or item.source_key


def source_kind(item: Item) -> SourceKind:
    """Source type from the ``source_key`` prefix (``Source.key`` convention), else from the kind."""
    prefix = item.source_key.split(':', 1)[0]
    return _KIND_BY_PREFIX.get(prefix) or _KIND_BY_ITEM[ItemKind(item.kind)]


def story_id_for(item_id: str) -> str:
    """The id of the story ``item_id`` founds: a pure function of the item id, so a replay after a
    crash founds the same story again rather than a second one."""
    return 'st_' + hashlib.sha1(('intel:story:' + item_id).encode()).hexdigest()[:12]


@dataclass(frozen=True)
class Member:
    """What story stats and the breaking rule (WP3.2) read of a member item.

    ``author``: author_key(item).
    ``retweet_of``: item id of the retweeted original.
    """
    item_id: str
    author: str
    source_kind: str
    published_at: datetime
    tickers: tuple[str, ...] = ()
    retweet_of: str | None = None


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


@dataclass
class ClusterResult(RoundResult):
    """``saved`` = items given a story. ``touched``: live stories changed this round (first-touch
    order); ``created``: those founded this round — a hint only (a replay after a crash may not list
    a story it founded), so WP3.2 judges newness by ``Story.first_seen``; ``merged``:
    ``(loser, survivor)`` folds done this round (the loser is no longer in ``touched``)."""
    touched: list[str] = field(default_factory=list)
    created: list[str] = field(default_factory=list)
    merged: list[tuple[str, str]] = field(default_factory=list)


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
        self.merged_into_of: dict[str, str | None] = {}
        self.embedded_without_qdrant_point: list[str] = []
        self.given_up: list[str] = []

    def state(self, story_id: str) -> _StoryState:
        if story_id not in self.states:
            members = story_members(self.db, story_id)
            member_ids = {m.item_id for m in members}
            originals = [m.item_id for m in members if m.retweet_of not in member_ids]
            vecs = ({k: _unit(v) for k, v in self.vectors.item_vectors(originals).items()}
                    if originals else {})
            self.states[story_id] = _StoryState(members, vecs)
        return self.states[story_id]

    def root(self, story_id: str) -> str:
        """The live story ``story_id`` was (transitively) merged into; itself when live."""
        seen = {story_id}
        while True:
            if story_id not in self.merged_into_of:
                story = get(self.db, Story, story_id=story_id)
                self.merged_into_of[story_id] = story.merged_into if story is not None else None
            nxt = self.merged_into_of[story_id]
            if nxt is None or nxt in seen:
                return story_id
            seen.add(nxt)
            story_id = nxt

    def _retweet_story(self, item: Item) -> str | None:
        if not item.retweeted_id:
            return None
        original = get(self.db, Item, item_id=item.retweeted_id)
        if original is None or original.story_id is None:
            return None
        story_id = self.root(original.story_id)
        return story_id if self._fits(story_id, item) else None

    def _fits(self, story_id: str, item: Item) -> bool:
        """The story has members (a stale payload may name one without any in Mongo) and stays
        within the window with ``item`` in it."""
        st = self.state(story_id)
        if not st.members:
            return False
        t = item.published_at
        return max(st.last_seen, t) - min(st.first_seen, t) <= self.window

    def _accepts(self, story_id: str, item: Item, vec: np.ndarray) -> bool:
        if not self._fits(story_id, item):
            return False
        centroid = self.state(story_id).centroid()
        return centroid is not None and \
            float(centroid @ vec) >= self.settings.stories.centroid_min

    def decide(self, item: Item, vec: np.ndarray | None) -> tuple[str | None, list[str]]:
        """``(story, stories to fold into it)`` for ``item``; story None when it has no vector and
        no retweeted story. Every accepted candidate story is collected; the oldest (first_seen,
        then id) survives and the others are folded into it while the union stays within the
        window. Merged stories are never candidates: a hit on one counts for its survivor."""
        story_id = self._retweet_story(item)
        if story_id is not None:
            return story_id, []
        if vec is None:
            return None, []
        t = item.published_at
        hits = self.vectors.search_items(
            vec.tolist(), limit=self.settings.stories.search_limit, since=t - self.window,
            until=t + self.window, with_story=True, exclude_ids=[item.item_id],
            score_threshold=self.settings.embed.same_story_threshold)
        tried: set[str] = set()
        accepted: list[str] = []
        for hit in hits:
            sid = hit.payload.get('story_id')
            if not sid:
                continue
            sid = self.root(sid)
            if sid in tried:
                continue
            tried.add(sid)
            if self._accepts(sid, item, vec):
                accepted.append(sid)
        if not accepted:
            return story_id_for(item.item_id), []
        accepted.sort(key=lambda sid: (self.state(sid).first_seen, sid))
        survivor, losers = accepted[0], []
        first = min(self.state(survivor).first_seen, t)
        last = max(self.state(survivor).last_seen, t)
        for sid in accepted[1:]:
            st = self.state(sid)
            lo, hi = min(first, st.first_seen), max(last, st.last_seen)
            if hi - lo <= self.window:
                losers.append(sid)
                first, last = lo, hi
        return survivor, losers

    def fold(self, loser: str, survivor: str) -> None:
        """Move the loser's members into the survivor. The caller has already set
        ``loser.merged_into``; the loser's zero counts are written last, so a story still marked
        merged with members left is an unfinished fold (``repair`` completes it). Qdrant payloads
        move before Mongo, so an interrupted fold stays re-findable."""
        ids = [m.item_id for m in story_members(self.db, loser)]
        if ids:
            self.vectors.set_item_payload(ids, story_id=survivor)
            for item_id in ids:
                set_fields(self.db, Item, {'item_id': item_id}, story_id=survivor)
        members = story_members(self.db, survivor)
        if members:
            write_story(self.db, survivor, members)
        set_fields(self.db, Story, {'story_id': loser}, item_count=0, author_count=0,
                   source_kinds=[], tickers=[])
        self.merged_into_of[loser] = survivor
        self.states.pop(loser, None)
        self.states.pop(survivor, None)
        if loser in self.result.touched:
            self.result.touched.remove(loser)
        if loser in self.result.created:
            self.result.created.remove(loser)
        self.result.merged.append((loser, survivor))

    def repair(self) -> None:
        """Finish folds a crash interrupted (merged_into set, members or counts left). A story never
        folds into itself (``root`` stops at a merge cycle)."""
        for story in find(self.db, Story, {'merged_into': {'$ne': None}, 'item_count': {'$gt': 0}}):
            survivor = self.root(story.story_id)
            if survivor != story.story_id:
                self.fold(story.story_id, survivor)

    def _touch(self, story_id: str, item: Item) -> None:
        if story_id not in self.result.touched:
            self.result.touched.append(story_id)
            if story_id == story_id_for(item.item_id):
                self.result.created.append(story_id)

    def cluster(self, item: Item, vec: np.ndarray | None) -> None:
        key = {'item_id': item.item_id}
        replay_keeps_committed_decision = item.story_id is not None
        if replay_keeps_committed_decision:
            story_id, losers = self.root(item.story_id), []
        else:
            story_id, losers = self.decide(item, vec)
        if story_id is None:
            if item_text(item, self.settings.embed):
                if item.vector_losses < self.settings.embed.max_vector_losses:
                    self.embedded_without_qdrant_point.append(item.item_id)
                    set_fields(self.db, Item, key, embedded_at=None, vector_losses=item.vector_losses + 1)
                    return
                self.given_up.append(item.item_id)
            set_fields(self.db, Item, key, clustered_at=utcnow())
            return
        for loser in losers:
            set_fields(self.db, Story, {'story_id': loser}, merged_into=story_id)
            self.merged_into_of[loser] = story_id
        if item.story_id != story_id:
            set_fields(self.db, Item, key, story_id=story_id)
            item = item.model_copy(update={'story_id': story_id})
        for loser in losers:
            self.fold(loser, story_id)
        self.state(story_id).add(member(item), vec)
        write_story(self.db, story_id, story_members(self.db, story_id))
        self.vectors.set_item_payload([item.item_id], story_id=story_id)
        set_fields(self.db, Item, key, clustered_at=utcnow())
        self.result.saved += 1
        self._touch(story_id, item)


def cluster_pending(db: Database, settings: IntelSettings, vectors: VectorStore) -> ClusterResult:
    """One round over the clustering backlog, oldest first; stops at the first failing item (it and
    the rest stay pending). Skipped, or stopped before the next item, while ``rebuild_vectors``
    holds its lease (payloads written during a rebuild would be lost at the swap)."""
    result = ClusterResult()
    if rebuild_running(db, settings):
        result.skip(REBUILD_NOTE)
        return result
    rnd = _Round(db, settings, vectors, result)
    try:
        rnd.repair()
    except Exception as exc:  # pylint: disable=broad-exception-caught
        result.fail(f'finish merges: {type(exc).__name__}: {exc}')
        return result
    items = find(db, Item, {'embedded_at': {'$ne': None}, 'linked_at': {'$ne': None},
                            'clustered_at': None},
                 sort=[('published_at', 1), ('item_id', 1)],
                 limit=settings.stories.max_per_round)
    if not items:
        return result
    try:
        vecs = {k: _unit(v) for k, v in vectors.item_vectors([i.item_id for i in items]).items()}
    except Exception as exc:  # pylint: disable=broad-exception-caught
        result.fail(f'read vectors: {type(exc).__name__}: {exc}')
        return result
    for item in items:
        if rebuild_running(db, settings):
            result.skip(REBUILD_NOTE)
            break
        try:
            rnd.cluster(item, vecs.get(item.item_id))
        except Exception as exc:  # pylint: disable=broad-exception-caught
            result.fail(f'cluster {item.item_id}: {type(exc).__name__}: {exc}')
            break
    missing = rnd.embedded_without_qdrant_point
    if missing:
        log.warning('%d embedded items have no vector in Qdrant; back to the embedding queue: %s',
                    len(missing), ', '.join(missing))
        result.skip(NO_VECTOR_NOTE)
    if rnd.given_up:
        log.error('%d items lost their vector more than %d times; no story: %s', len(rnd.given_up),
                  settings.embed.max_vector_losses, ', '.join(rnd.given_up))
        result.skip(VECTOR_LOST_NOTE)
    return result
