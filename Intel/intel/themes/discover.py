from __future__ import annotations

import logging
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import numpy as np
from pymongo.database import Database

from intel.config import IntelSettings
from intel.config.defaults import ThemeCfg
from intel.contracts import LIVE_THEMES, Item, RoundResult, Story, Theme, utcnow
from intel.llm.base import MUST_WAIT, LLMClient, Outcome
from intel.process.embed import rebuild_running
from intel.process.stories import author_key, source_kind
from intel.store import find, insert_new, set_fields, survivor
from intel.store.vectors import VectorStore
from intel.themes.hdbscan import hdbscan_labels
from intel.themes.keywords import ctfidf, tokens
from intel.themes.maintain import refresh_theme, story_basket
from intel.themes.naming import FAMILY, SYSTEM, Candidate, ThemeNameOut, naming_prompt
from intel.themes.vectors import members_of, read_item_vectors, story_vectors

log = logging.getLogger(__name__)

WINDOW = timedelta(days=7)
MIN_SAMPLES = 3
MAX_POOL = 3000
MAX_NAMED_PER_ROUND = 5
ASK_AGAIN_AFTER_REJECTION = timedelta(hours=24)
ASK_AGAIN_AFTER_FAILURE = timedelta(hours=6)
SHARE_ALREADY_ASKED = 0.5
NEAREST_THEMES = 5
KEYWORDS = 10
KEYWORD_MIN_STORIES = 2
KEYWORD_ITEM_CHARS = 2000
NAME_ZH_CHARS, NAME_EN_CHARS, DESCRIPTION_CHARS = 40, 80, 500
PURPOSE = 'theme_name'

REBUILD_NOTE = 'discover: vector rebuild in progress; discovery skipped'
STOPPED_NOTE = 'discover: LLM {}; theme naming skipped'
NAME_FAILED_NOTE = 'discover: LLM could not name a cluster; asked again later'


@dataclass
class DiscoverResult(RoundResult):
    created: list[str] = field(default_factory=list)
    attached: list[str] = field(default_factory=list)
    rejected: int = 0


def load_pool(db: Database, now: datetime) -> list[Story]:
    stories = find(db, Story, {'merged_into': None, 'assigned_at': {'$ne': None}, 'primary_theme_id': None,
                               'last_seen': {'$gte': now - WINDOW}},
                   sort=[('last_seen', -1), ('story_id', 1)], limit=MAX_POOL)
    if len(stories) == MAX_POOL:
        log.warning('discover: only the newest %d unassigned stories are clustered', MAX_POOL)
    return sorted(stories, key=lambda s: (s.first_seen, s.story_id))


def _terms(items: Sequence[Item]) -> set[str]:
    return set().union(*(tokens(f'{i.title}\n{i.text}'[:KEYWORD_ITEM_CHARS], tickers=i.tickers) for i in items))


def _passes(cand: Candidate, cfg: ThemeCfg) -> bool:
    return len(cand.stories) >= cfg.min_events and cand.authors >= cfg.min_authors and \
        len(cand.families) >= cfg.min_source_kinds and float(cand.closeness.mean()) >= cfg.min_cohesion


def find_candidates(cfg: ThemeCfg, stories: Sequence[Story], members: Mapping[str, Sequence[Item]],
                    vecs: Mapping[str, np.ndarray]) -> list[Candidate]:
    stories = [s for s in stories if s.story_id in vecs]
    if len(stories) < cfg.min_cluster_size:
        return []
    matrix = np.array([vecs[s.story_id] for s in stories])
    labels = hdbscan_labels(matrix, cfg.min_cluster_size, MIN_SAMPLES)
    rows = [np.flatnonzero(labels == label) for label in np.unique(labels)]
    keywords = ctfidf([[_terms(members[stories[r].story_id]) for r in group] for group in rows],
                      top=KEYWORDS, min_docs=KEYWORD_MIN_STORIES)
    out = []
    for group, words in zip(rows, keywords):
        if labels[group[0]] == -1:
            continue
        chosen = [stories[r] for r in group]
        items = [i for s in chosen for i in members[s.story_id]]
        cand = Candidate(chosen, matrix[group], authors=len({author_key(i) for i in items if not i.retweeted_id}),
                         families=sorted({FAMILY[source_kind(i)] for i in items}), keywords=words)
        log.info('discover: cluster of %d stories, %d authors, %s, cohesion %.3f', len(chosen), cand.authors,
                 '/'.join(cand.families), cand.closeness.mean())
        if _passes(cand, cfg):
            out.append(cand)
    return sorted(out, key=lambda c: (-c.authors, -len(c.stories), c.stories[0].story_id))


def _asked_lately(cand: Candidate, now: datetime) -> bool:
    waiting = sum(s.discover_after is not None and s.discover_after > now for s in cand.stories)
    return waiting >= SHARE_ALREADY_ASKED * len(cand.stories)


def new_theme_id() -> str:
    return f'th_{uuid.uuid4().hex[:12]}'


def _create(db: Database, cfg: ThemeCfg, store: VectorStore, cand: Candidate, named: ThemeNameOut,
            now: datetime) -> Theme:
    """The theme before its stories: after a crash in between, the next round finds the theme as a duplicate."""
    theme = Theme(theme_id=new_theme_id(), name_zh=named.name_zh.strip()[:NAME_ZH_CHARS],
                  name_en=named.name_en.strip()[:NAME_EN_CHARS],
                  description=named.description.strip()[:DESCRIPTION_CHARS],
                  keywords=cand.keywords, basket=story_basket(db, cand.stories, cfg),
                  first_seen=min(s.first_seen for s in cand.stories),
                  last_active=max(s.last_seen for s in cand.stories),
                  created_at=now)
    store.upsert_theme(theme.theme_id, centroid=cand.centroid, seed=cand.centroid, status=theme.status)
    insert_new(db, [theme])
    log.info('discover: new theme %s %r / %r', theme.theme_id, theme.name_zh, theme.name_en)
    return theme


class _Round:
    def __init__(self, db: Database, cfg: ThemeCfg, store: VectorStore, client: LLMClient, now: datetime):
        self.db, self.cfg, self.store, self.client, self.now = db, cfg, store, client, now
        self.result = DiscoverResult()

    def candidates(self) -> list[Candidate]:
        pool = load_pool(self.db, self.now)
        self.members = members_of(self.db, pool)
        self.item_vectors = read_item_vectors(self.store, self.members)
        found = find_candidates(self.cfg, pool, self.members, story_vectors(self.members, self.item_vectors))
        return [c for c in found if not _asked_lately(c, self.now)]

    def _existing(self, cand: Candidate) -> list[Theme]:
        hits = self.store.search_themes(cand.centroid, limit=NEAREST_THEMES, statuses=LIVE_THEMES)
        themes = [survivor(self.db, Theme, theme_id=hit.key) for hit in hits]
        return list({t.theme_id: t for t in themes if t is not None}.values())

    def _ask_later(self, cand: Candidate, wait: timedelta) -> None:
        for story in cand.stories:
            set_fields(self.db, Story, {'story_id': story.story_id}, discover_after=self.now + wait)

    def name(self, cand: Candidate) -> bool:
        existing = self._existing(cand)
        got = self.client.generate(PURPOSE, ThemeNameOut, system=SYSTEM,
                                   prompt=naming_prompt(cand, self.members, self.item_vectors, existing))
        if got.outcome in MUST_WAIT:
            self.result.skip(STOPPED_NOTE.format(got.outcome.value))
            return False
        if not got.ok or (got.value.market_relevant and not (got.value.name_zh.strip() and got.value.name_en.strip())):
            log.warning('discover: no usable name (%s): %s', got.outcome, got.error)
            self.result.skip(NAME_FAILED_NOTE)
            self._ask_later(cand, ASK_AGAIN_AFTER_FAILURE)
        elif not got.value.market_relevant:
            self.result.rejected += 1
            self._ask_later(cand, ASK_AGAIN_AFTER_REJECTION)
        else:
            self._claim(cand, got.value, {t.theme_id: t for t in existing})
        return True

    def _claim(self, cand: Candidate, named: ThemeNameOut, existing: Mapping[str, Theme]) -> None:
        theme = existing.get(named.duplicate_of or '')
        if theme is None:
            theme = _create(self.db, self.cfg, self.store, cand, named, self.now)
            self.result.created.append(theme.theme_id)
        else:
            self.result.attached.append(theme.theme_id)
        for story in cand.stories:
            set_fields(self.db, Story, {'story_id': story.story_id}, primary_theme_id=theme.theme_id,
                       secondary_theme_ids=[], assigned_at=self.now)
        refresh_theme(self.db, self.cfg, self.store, theme.theme_id, self.now)
        self.result.saved += 1


def run_discover_round(db: Database, settings: IntelSettings, store: VectorStore, client: LLMClient,
                       now: datetime | None = None) -> DiscoverResult:
    rnd = _Round(db, settings.theme, store, client, now or utcnow())
    if rebuild_running(db):
        rnd.result.skip(REBUILD_NOTE)
    elif not client.available:
        rnd.result.skip(STOPPED_NOTE.format(Outcome.UNAVAILABLE.value))
    else:
        for cand in rnd.candidates()[:MAX_NAMED_PER_ROUND]:
            if not rnd.name(cand):
                break
    return rnd.result
