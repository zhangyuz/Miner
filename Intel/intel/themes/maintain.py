"""Theme maintenance (spec §9.3 step 4; plan docs/superpowers/plans/2026-12-13-intel-wp4.1-4.3.md, WP4.3).

``run_maintain_round`` (daily, or after discovery), in this order:

1. **Repair merges** a crash interrupted: stories still pointing at a merged theme are repointed to its live root,
   the survivor gets its ``merge_in`` lineage event, the loser's Qdrant point is deleted.
2. **Refresh** every live (active/dormant) theme from its stories (``assign.refresh_theme``): ``last_active``,
   reactivation of a dormant theme with a recent story, centroid over the sliding window.
3. **Dormancy**: an active theme without a new story for ``theme.dormant_after_hours`` → status dormant (``stage``
   is WP5.3's and never written here), lineage ``dormant``, Qdrant payload. It stays searchable, so a new story
   reactivates it. Paused (fixed note) while no item was fetched in ``theme_assign.dormancy_fetch_hours``: a
   collection outage is not silence.
4. **Merges**: live themes whose centroids have cosine ≥ ``theme_assign.merge_threshold``, best pair first, each
   theme at most once per round. The smaller (fewer live primary stories, then younger, then larger id) is merged
   into the other: loser ``status``/``merged_into``/lineage (the commit point) → survivor lineage, ``first_seen``,
   ``last_active`` → stories repointed (payloads first) → loser point deleted → survivor refreshed. Ids are never
   deleted or reused. No LLM confirmation (the entry has no client): the threshold is set high instead.
5. **Baskets**: tickers of the live primary stories in ``theme.basket_window_days`` before ``last_active``, one vote
   per story, symbols with at least ``theme_assign.basket_min_stories`` votes, weighted by
   ``scoring.price.basket_weights``. An existing (e.g. seeded) basket stays until the window holds
   ``basket_seed_min_stories`` stories; an empty result keeps the current basket.
6. **Split flag**: ``split_candidate`` = cosine(centroid, seed) < ``theme_assign.split_drift`` (written on change).

Every step recomputes from Mongo, so a rerun or a replay after a crash converges. Single writer (``intel_process``,
concurrency 1) with assignment and discovery. Skipped while ``rebuild_vectors`` holds its lease.
"""
from __future__ import annotations

import logging
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import numpy as np
from pymongo.database import Database

from intel.config.defaults import IntelSettings
from intel.contracts import (BasketMember, Item, LineageEvent, RoundResult, StageState, Story, Theme,
                             ThemeStatus, utcnow)
from intel.process.embed import rebuild_running
from intel.scoring.price import basket_weights
from intel.store import find, get, set_fields, upsert
from intel.store.vectors import VectorStore
from intel.themes._budget import Clock, RoundBudget
from intel.themes.assign import LIVE, live_theme, refresh_theme, set_story_themes

log = logging.getLogger(__name__)

REBUILD_NOTE = 'maintain: vector rebuild in progress; maintenance skipped'
DORMANCY_PAUSED_NOTE = 'maintain: no items fetched recently; dormancy paused'
BUDGET_NOTE = 'maintain: round time budget used; the other themes are refreshed next round'
REFRESH_CURSOR = 'maintain_refresh_cursor'


@dataclass
class MaintainResult(RoundResult):
    """``saved`` = themes changed. ``merged``: ``(loser, survivor)``; ``repaired``: merged themes whose
    unfinished merge was completed; the other lists name the themes each step changed."""
    dormant: list[str] = field(default_factory=list)
    reactivated: list[str] = field(default_factory=list)
    merged: list[tuple[str, str]] = field(default_factory=list)
    repaired: list[str] = field(default_factory=list)
    baskets: list[str] = field(default_factory=list)
    split_flagged: list[str] = field(default_factory=list)


def _cos(a, b) -> float:
    a, b = np.asarray(a, dtype=float), np.asarray(b, dtype=float)
    norm = float(np.linalg.norm(a) * np.linalg.norm(b))
    return float(a @ b) / norm if norm else 0.0


def _pointing_at(db: Database, theme_id: str) -> list[Story]:
    return find(db, Story, {'merged_into': None, '$or': [{'primary_theme_id': theme_id},
                                                          {'secondary_theme_ids': theme_id}]})


def repoint_stories(db: Database, vectors: VectorStore, loser: str, survivor: str, now: datetime) -> int:
    """Rewrite the live stories naming ``loser`` (primary or secondary) to ``survivor``. Returns how many."""
    stories = _pointing_at(db, loser)
    for story in stories:
        primary = survivor if story.primary_theme_id == loser else story.primary_theme_id
        secondary = [survivor if t == loser else t for t in story.secondary_theme_ids]
        set_story_themes(db, vectors, story.story_id, primary, secondary, story.assigned_at or now)
    return len(stories)


def _finish_merge(db: Database, settings: IntelSettings, vectors: VectorStore, loser: Theme,
                  now: datetime) -> None:
    """Everything after a merge's commit point (idempotent)."""
    target = get(db, Theme, theme_id=loser.merged_into)
    root = live_theme(db, loser.merged_into)
    if target is not None and not any(ev.op == 'merge_in' and ev.other_id == loser.theme_id
                                      for ev in target.lineage):
        set_fields(db, Theme, {'theme_id': target.theme_id}, lineage=[
            *target.lineage, LineageEvent(at=now, op='merge_in', other_id=loser.theme_id)])
    if root is not None:
        updates = {}
        if loser.first_seen < root.first_seen:
            updates['first_seen'] = loser.first_seen
        if loser.last_active > root.last_active:
            updates['last_active'] = loser.last_active
        if updates:
            set_fields(db, Theme, {'theme_id': root.theme_id}, **updates)
        repoint_stories(db, vectors, loser.theme_id, root.theme_id, now)
    vectors.delete_themes([loser.theme_id])
    if root is not None:
        refresh_theme(db, settings, vectors, root.theme_id, now)


def merge_themes(db: Database, settings: IntelSettings, vectors: VectorStore, loser_id: str,
                 survivor_id: str, now: datetime) -> None:
    """Merge ``loser_id`` into ``survivor_id`` (both live). The loser's id stays, pointing at the survivor;
    the write of its ``merged_into`` is the commit point."""
    loser = get(db, Theme, theme_id=loser_id)
    if loser is None or loser_id == survivor_id:
        raise ValueError(f'cannot merge {loser_id} into {survivor_id}')
    if loser.status != ThemeStatus.MERGED:
        lineage = [*loser.lineage, LineageEvent(at=now, op='merged_into', other_id=survivor_id)]
        set_fields(db, Theme, {'theme_id': loser_id}, status=ThemeStatus.MERGED.value,
                   merged_into=survivor_id, lineage=lineage)
        loser = get(db, Theme, theme_id=loser_id)
    _finish_merge(db, settings, vectors, loser, now)


class _Round:

    def __init__(self, db: Database, settings: IntelSettings, vectors: VectorStore,
                 result: MaintainResult, now: datetime, budget: RoundBudget):
        self.db, self.settings, self.vectors, self.result, self.now = db, settings, vectors, result, now
        self.cfg = settings.theme_assign
        self.budget = budget

    def each(self, step: str, themes: list[Theme], fn: Callable[[Theme], bool]) -> None:
        """Run ``fn`` per theme; a failing theme is reported and the others still run."""
        for theme in themes:
            try:
                if fn(theme):
                    self.result.saved += 1
            except Exception as exc:  # pylint: disable=broad-exception-caught  # one theme, not all
                self.result.fail(f'{step} {theme.theme_id}: {type(exc).__name__}: {exc}')

    def live(self) -> list[Theme]:
        return find(self.db, Theme, {'status': {'$in': list(LIVE)}}, sort=[('theme_id', 1)])

    def repair(self, theme: Theme) -> bool:
        target = get(self.db, Theme, theme_id=theme.merged_into)
        unfinished = bool(_pointing_at(self.db, theme.theme_id)) or \
            self.vectors.theme_vector(theme.theme_id) is not None or \
            (target is not None and not any(ev.op == 'merge_in' and ev.other_id == theme.theme_id
                                            for ev in target.lineage))
        if unfinished:
            log.warning('finishing the interrupted merge of theme %s into %s', theme.theme_id,
                        theme.merged_into)
            _finish_merge(self.db, self.settings, self.vectors, theme, self.now)
            self.result.repaired.append(theme.theme_id)
        return unfinished

    def refresh_in_turn(self) -> None:
        """Refresh live themes, starting after the one the last round refreshed last, until the
        budget is spent (at least one per round): a long theme list is covered over rounds."""
        state = get(self.db, StageState, name=REFRESH_CURSOR)
        after = state.data.get('after', '') if state else ''
        live = self.live()
        last = None
        for n, theme in enumerate([t for t in live if t.theme_id > after] +
                                  [t for t in live if t.theme_id <= after]):
            if n and self.budget.spent():
                self.result.skip(BUDGET_NOTE)
                break
            self.each('refresh', [theme], self.refresh)
            last = theme.theme_id
        if last is not None:
            upsert(self.db, StageState(name=REFRESH_CURSOR, data={'after': last}))

    def refresh(self, theme: Theme) -> bool:
        if refresh_theme(self.db, self.settings, self.vectors, theme.theme_id, self.now):
            self.result.reactivated.append(theme.theme_id)
            return True
        return False

    def dormancy(self, theme: Theme) -> bool:
        if theme.status != ThemeStatus.ACTIVE or \
                self.now - theme.last_active <= timedelta(hours=self.settings.theme.dormant_after_hours):
            return False
        set_fields(self.db, Theme, {'theme_id': theme.theme_id}, status=ThemeStatus.DORMANT.value,
                   lineage=[*theme.lineage, LineageEvent(at=self.now, op='dormant')])
        self.vectors.update_theme(theme.theme_id, status=ThemeStatus.DORMANT.value)
        self.result.dormant.append(theme.theme_id)
        log.info('theme %s dormant (last active %s)', theme.theme_id, theme.last_active)
        return True

    def collecting(self) -> bool:
        """True when an item was fetched within ``dormancy_fetch_hours`` (collection is not down)."""
        newest = find(self.db, Item, {}, sort=[('fetched_at', -1)], limit=1)
        return bool(newest) and \
            self.now - newest[0].fetched_at <= timedelta(hours=self.cfg.dormancy_fetch_hours)

    def _size(self, theme: Theme) -> tuple:
        """Merge order: the smallest tuple (most stories, then oldest, then id) survives."""
        stories = len(find(self.db, Story, {'primary_theme_id': theme.theme_id, 'merged_into': None}))
        return (-stories, theme.first_seen, theme.theme_id)

    def merges(self) -> None:
        live = {t.theme_id: t for t in self.live()}
        pairs: dict[tuple[str, str], float] = {}
        for theme_id in live:
            vec = self.vectors.theme_vector(theme_id)
            if vec is None:
                continue
            for hit in self.vectors.search_themes(vec, limit=self.cfg.merge_search_limit + 1,
                                                  statuses=list(LIVE),
                                                  score_threshold=self.cfg.merge_threshold):
                if hit.key != theme_id and hit.key in live:
                    pair = tuple(sorted((theme_id, hit.key)))
                    pairs[pair] = max(pairs.get(pair, -1.0), hit.score)
        done: set[str] = set()
        for (a, b), score in sorted(pairs.items(), key=lambda kv: (-kv[1], kv[0])):
            if a in done or b in done:
                continue
            survivor, loser = sorted((live[a], live[b]), key=self._size)
            try:
                merge_themes(self.db, self.settings, self.vectors, loser.theme_id, survivor.theme_id,
                             self.now)
            except Exception as exc:  # pylint: disable=broad-exception-caught
                self.result.fail(f'merge {loser.theme_id} into {survivor.theme_id}: '
                                 f'{type(exc).__name__}: {exc}')
                continue
            done.update((a, b))
            self.result.merged.append((loser.theme_id, survivor.theme_id))
            self.result.saved += 1
            log.info('theme %s merged into %s (centroid cosine %.3f)', loser.theme_id,
                     survivor.theme_id, score)

    def basket(self, theme: Theme) -> bool:
        since = theme.last_active - timedelta(days=self.settings.theme.basket_window_days)
        stories = find(self.db, Story, {'primary_theme_id': theme.theme_id, 'merged_into': None,
                                        'last_seen': {'$gte': since}})
        seeded_or_earlier_basket_stays = theme.basket and len(stories) < self.cfg.basket_seed_min_stories
        if seeded_or_earlier_basket_stays:
            return False
        votes: Counter[str] = Counter()
        for story in stories:
            votes.update(set(story.tickers))
        votes = Counter({sym: n for sym, n in votes.items() if n >= self.cfg.basket_min_stories})
        price = self.settings.price
        basket: list[BasketMember] = basket_weights(
            votes, max_weight=self.settings.theme.basket_max_weight,
            min_members=price.basket_min_members, max_members=price.basket_max_members)
        if not basket or basket == theme.basket:
            return False
        set_fields(self.db, Theme, {'theme_id': theme.theme_id}, basket=basket)
        self.result.baskets.append(theme.theme_id)
        return True

    def split_flag(self, theme: Theme) -> bool:
        centroid = self.vectors.theme_vector(theme.theme_id, 'centroid')
        seed = self.vectors.theme_vector(theme.theme_id, 'seed')
        if centroid is None or seed is None:
            return False
        flag = _cos(centroid, seed) < self.cfg.split_drift
        if flag == theme.split_candidate:
            return False
        set_fields(self.db, Theme, {'theme_id': theme.theme_id}, split_candidate=flag)
        if flag:
            self.result.split_flagged.append(theme.theme_id)
            log.info('theme %s drifted from its seed: split candidate', theme.theme_id)
        return True


def run_maintain_round(db: Database, settings: IntelSettings, vectors: VectorStore, *,
                       now: datetime | None = None,
                       clock: Clock = time.monotonic) -> MaintainResult:
    """One maintenance round over every theme (module doc). ``now`` replaces the clock (replays).
    The refresh step stops once ``theme_assign.maintain_budget_s`` of wall clock (``clock``) is
    spent and the next round continues after the last theme refreshed; the other steps are cheap
    and always run. A vector rebuild that starts mid-round stops the remaining steps."""
    result = MaintainResult()
    budget = RoundBudget(settings.theme_assign.maintain_budget_s, clock)
    rnd = _Round(db, settings, vectors, result, now or utcnow(), budget)

    def dormancy() -> None:
        if rnd.collecting():
            rnd.each('dormancy', rnd.live(), rnd.dormancy)
        else:
            log.warning('maintain: no item fetched in %d h; dormancy paused',
                        settings.theme_assign.dormancy_fetch_hours)
            result.skip(DORMANCY_PAUSED_NOTE)

    steps = [('repair merges', lambda: rnd.each('repair merge', find(
                 db, Theme, {'status': ThemeStatus.MERGED.value}), rnd.repair)),
             ('refresh', rnd.refresh_in_turn),
             ('dormancy', dormancy),
             ('merges', rnd.merges),
             ('baskets', lambda: rnd.each('basket', rnd.live(), rnd.basket)),
             ('split flags', lambda: rnd.each('split flag', rnd.live(), rnd.split_flag))]
    for name, step in steps:
        if rebuild_running(db, settings):
            result.skip(REBUILD_NOTE)
            break
        try:
            step()
        except Exception as exc:  # pylint: disable=broad-exception-caught  # one step, not the others
            result.fail(f'{name}: {type(exc).__name__}: {exc}')
    log.info('maintain: %d dormant, %d reactivated, %d merged, %d repaired, %d baskets, %d split flags',
             len(result.dormant), len(result.reactivated), len(result.merged), len(result.repaired),
             len(result.baskets), len(result.split_flagged))
    return result
