"""Which collection each contract lives in, its natural key, and its indexes."""
from __future__ import annotations

from dataclasses import dataclass

from pydantic import BaseModel
from pymongo import ASCENDING, DESCENDING, IndexModel
from pymongo.database import Database

from intel.contracts import (Alert, Brief, Call, Item, LlmBatch, LlmUsage, Source, StageState, Story, Theme,
                             ThemeMetric, XAuthor, YoutubeVideo)

SETTINGS_COLLECTION = 'intel_setting'


@dataclass(frozen=True)
class Spec:
    """A collection: its contract model, key fields and indexes. ``immutable`` fields are fixed once
    stored; a spec with any is append-only (no whole-document replace)."""
    name: str
    model: type[BaseModel]
    key: tuple[str, ...]
    indexes: tuple[IndexModel, ...] = ()
    immutable: frozenset[str] = frozenset()

    @property
    def key_index_name(self) -> str:
        return 'key_' + '_'.join(self.key)

    def key_filter(self, obj: BaseModel) -> dict:
        return {f: getattr(obj, f) for f in self.key}

    def all_indexes(self) -> list[IndexModel]:
        unique = IndexModel([(f, ASCENDING) for f in self.key], unique=True,
                            name=self.key_index_name)
        return [unique, *self.indexes]


def _ix(*fields: str) -> IndexModel:
    return IndexModel([(f.lstrip('-'), DESCENDING if f.startswith('-') else ASCENDING)
                       for f in fields])


SPECS: dict[type[BaseModel], Spec] = {s.model: s for s in (
    Spec('intel_source', Source, ('key',)),
    Spec('intel_item', Item, ('item_id',),
         (_ix('-published_at'), _ix('kind', '-published_at'), _ix('story_id'), _ix('tickers'),
          _ix('embedded_at'), _ix('linked_at'), _ix('clustered_at'),
          _ix('fetched_at', 'item_id'), _ix('-published_at', '-item_id'), _ix('story_id', 'published_at')),
         immutable=frozenset({'item_id', 'kind', 'source_key', 'author', 'published_at',
                              'fetched_at', 'title', 'text', 'url', 'links', 'media',
                              'quoted_id', 'retweeted_id', 'reply_to_id'})),
    Spec('intel_x_author', XAuthor, ('username',)),
    Spec('intel_youtube', YoutubeVideo, ('video_id',), (_ix('status', 'published_at'), _ix('-published_at'))),
    Spec('intel_story', Story, ('story_id',), (_ix('-last_seen'), _ix('primary_theme_id'),
                                               _ix('secondary_theme_ids'), _ix('tickers'),
                                               _ix('assigned_at'))),
    Spec('intel_theme', Theme, ('theme_id',), (_ix('status', '-last_active'),)),
    Spec('intel_theme_metric', ThemeMetric, ('theme_id', 'period', 'ts'), (_ix('period', 'ts'),)),
    Spec('intel_call', Call, ('theme_id', 'trade_date', 'direction'), (_ix('trade_date'),)),
    Spec('intel_alert', Alert, ('alert_id',), (_ix('kind', 'status', 'created_at'),
                                               _ix('kind', 'created_at'))),
    Spec('intel_brief', Brief, ('kind', 'day'), (_ix('-created_at'),)),
    Spec('intel_state', StageState, ('name',)),
    Spec('intel_llm_usage', LlmUsage, ('date', 'model', 'purpose')),
    Spec('intel_llm_batch', LlmBatch, ('batch_id',), (_ix('status', 'submitted_at'),)),
)}


def ensure_indexes(db: Database) -> None:
    """Create every collection's indexes. Run at worker start (WP0.3) and by the test harness."""
    for spec in SPECS.values():
        db[spec.name].create_indexes(spec.all_indexes())
