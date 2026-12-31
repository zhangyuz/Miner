from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from pymongo.database import Database

from intel.config import IntelSettings
from intel.config.defaults import ThemeCfg
from intel.contracts import (LIVE_THEMES, BasketMember, Item, LineageEvent, RoundResult, Story, Theme, ThemeStatus,
                             utcnow)
from intel.process.embed import rebuild_running
from intel.process.tickers import UNIVERSE_COLLECTION
from intel.scoring.price import MAX_BASKET, basket_weights
from intel.store import find, get, set_fields, survivor
from intel.store.vectors import VectorStore
from intel.themes.vectors import write_theme_vectors

log = logging.getLogger(__name__)

BASKET_DAYS = 14
BASKET_MIN_STORIES = 2
BASKET_STORY_SHARE = 0.15
STORIES_TO_REPLACE_A_BASKET = 5
MERGE_SEARCH_LIMIT = 5

REBUILD_NOTE = 'maintain: vector rebuild in progress; maintenance skipped'


@dataclass
class MaintainResult(RoundResult):
    merged: list[tuple[str, str]] = field(default_factory=list)


def _stories_of(db: Database, theme_id: str, **more) -> list[Story]:
    return find(db, Story, {'merged_into': None, '$or': [{'primary_theme_id': theme_id},
                                                          {'secondary_theme_ids': theme_id}]}, **more)


def _items_known_until(db: Database) -> datetime:
    """Silence is measured up to the last collected item, so a collector outage puts no theme to sleep."""
    newest = find(db, Item, {}, sort=[('fetched_at', -1)], limit=1)
    return newest[0].fetched_at if newest else datetime.min


def story_basket(db: Database, stories: Sequence[Story], cfg: ThemeCfg) -> list[BasketMember]:
    named = Counter(symbol for story in stories for symbol in set(story.tickers))
    with_prices = db[UNIVERSE_COLLECTION].distinct('ticker', {'ticker': {'$in': list(named)}})
    enough = max(BASKET_MIN_STORIES, BASKET_STORY_SHARE * len(stories))
    return basket_weights({s: named[s] for s in with_prices if named[s] >= enough}, cfg.basket_max_weight, MAX_BASKET)


def _basket(db: Database, cfg: ThemeCfg, theme: Theme) -> list[BasketMember]:
    stories = find(db, Story, {'primary_theme_id': theme.theme_id, 'merged_into': None,
                               'last_seen': {'$gte': theme.last_active - timedelta(days=BASKET_DAYS)}})
    if theme.basket and len(stories) < STORIES_TO_REPLACE_A_BASKET:
        return theme.basket
    return story_basket(db, stories, cfg)


def _status_change(db: Database, cfg: ThemeCfg, theme: Theme, now: datetime) -> dict:
    asleep = theme.status == ThemeStatus.DORMANT
    until = now if asleep else _items_known_until(db)
    silent = until - theme.last_active > timedelta(hours=cfg.dormant_after_hours)
    if silent == asleep:
        return {}
    event = LineageEvent(at=now, op='reactivate' if asleep else 'dormant')
    return {'status': (ThemeStatus.ACTIVE if asleep else ThemeStatus.DORMANT).value,
            'lineage': [*theme.lineage, event], **({'reactivated_at': now} if asleep else {})}


def refresh_theme(db: Database, cfg: ThemeCfg, store: VectorStore, theme_id: str, now: datetime) -> None:
    theme = get(db, Theme, theme_id=theme_id)
    if theme is None or theme.status == ThemeStatus.MERGED:
        return
    latest = [s.last_seen for s in _stories_of(db, theme_id, sort=[('last_seen', -1)], limit=1)]
    fresh = theme.model_copy(update={'last_active': max([theme.last_active, *latest])})
    fresh = fresh.model_copy(update=_status_change(db, cfg, fresh, now))
    vectors = write_theme_vectors(db, store, fresh)
    fresh = fresh.model_copy(update={
        'basket': _basket(db, cfg, fresh),
        'split_candidate': bool(vectors) and float(vectors[0] @ vectors[1]) < cfg.split_drift})
    changed = {name: value for name, value in fresh if value != getattr(theme, name)}
    if changed:
        set_fields(db, Theme, {'theme_id': theme_id}, **changed)
        log.info('theme %s: %s', theme_id, ', '.join(sorted(changed)))


def _close_pairs(cfg: ThemeCfg, store: VectorStore, themes: dict[str, Theme]) -> list[tuple[str, str]]:
    pairs: dict[tuple[str, str], float] = {}
    for theme_id in themes:
        vec = store.theme_vector(theme_id)
        if vec is None:
            continue
        for hit in store.search_themes(vec, limit=MERGE_SEARCH_LIMIT + 1, statuses=LIVE_THEMES,
                                       score_threshold=cfg.merge_threshold):
            if hit.key != theme_id and hit.key in themes:
                pairs[min(theme_id, hit.key), max(theme_id, hit.key)] = hit.score
    return sorted(pairs, key=lambda pair: (-pairs[pair], pair))


def _merge(db: Database, loser: Theme, winner: Theme, now: datetime) -> None:
    set_fields(db, Theme, {'theme_id': winner.theme_id}, first_seen=min(winner.first_seen, loser.first_seen),
               last_active=max(winner.last_active, loser.last_active),
               lineage=[*winner.lineage, LineageEvent(at=now, op='merge_in', other_id=loser.theme_id)])
    set_fields(db, Theme, {'theme_id': loser.theme_id}, status=ThemeStatus.MERGED.value, merged_into=winner.theme_id,
               lineage=[*loser.lineage, LineageEvent(at=now, op='merged_into', other_id=winner.theme_id)])


def _merge_close_themes(db: Database, cfg: ThemeCfg, store: VectorStore, now: datetime) -> list[tuple[str, str]]:
    themes = {t.theme_id: t for t in find(db, Theme, {'status': {'$in': LIVE_THEMES}})}
    merged: list[tuple[str, str]] = []
    for pair in _close_pairs(cfg, store, themes):
        if any(theme_id in done for done in merged for theme_id in pair):
            continue
        by_size = sorted((themes[t] for t in pair),
                         key=lambda t: (-len(find(db, Story, {'primary_theme_id': t.theme_id, 'merged_into': None})),
                                        t.first_seen, t.theme_id))
        winner, loser = by_size
        _merge(db, loser, winner, now)
        merged.append((loser.theme_id, winner.theme_id))
        log.info('theme %s merged into %s', *merged[-1])
    return merged


def _move_stories_of_merged_themes(db: Database, store: VectorStore) -> None:
    """Runs for every merged theme each time, so an interrupted round is made up for."""
    merged = [t.theme_id for t in find(db, Theme, {'status': ThemeStatus.MERGED.value})]
    for old in merged:
        new = survivor(db, Theme, theme_id=old)
        for story in _stories_of(db, old) if new else ():
            primary = new.theme_id if story.primary_theme_id == old else story.primary_theme_id
            secondary = dict.fromkeys(new.theme_id if t == old else t for t in story.secondary_theme_ids)
            secondary.pop(primary, None)
            set_fields(db, Story, {'story_id': story.story_id}, primary_theme_id=primary,
                       secondary_theme_ids=list(secondary))
    store.delete_themes(merged)


def run_maintain_round(db: Database, settings: IntelSettings, store: VectorStore,
                       now: datetime | None = None) -> MaintainResult:
    result, now, cfg = MaintainResult(), now or utcnow(), settings.theme
    if rebuild_running(db):
        result.skip(REBUILD_NOTE)
        return result
    result.merged = _merge_close_themes(db, cfg, store, now)
    _move_stories_of_merged_themes(db, store)
    for theme in find(db, Theme, {'status': {'$in': LIVE_THEMES}}, sort=[('theme_id', 1)]):
        try:
            refresh_theme(db, cfg, store, theme.theme_id, now)
            result.saved += 1
        except Exception as exc:  # pylint: disable=broad-exception-caught
            log.exception('theme %s could not be refreshed', theme.theme_id)
            result.fail(f'refresh {theme.theme_id}: {type(exc).__name__}: {exc}')
    return result
