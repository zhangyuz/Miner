"""Which collection each contract lives in, its natural key, and its indexes."""
from __future__ import annotations

from dataclasses import dataclass

from pydantic import BaseModel
from pymongo import ASCENDING, DESCENDING, IndexModel
from pymongo.database import Database

from intel.contracts import (Alert, Call, Item, LlmUsage, Source, StageState, Story, Theme,
                             ThemeMetric, YoutubeVideo)

SETTINGS_COLLECTION = 'intel_setting'


@dataclass(frozen=True)
class Spec:
    name: str
    model: type[BaseModel]
    key: tuple[str, ...]
    indexes: tuple[IndexModel, ...] = ()

    def key_filter(self, obj: BaseModel) -> dict:
        return {f: getattr(obj, f) for f in self.key}

    def all_indexes(self) -> list[IndexModel]:
        unique = IndexModel([(f, ASCENDING) for f in self.key], unique=True,
                            name='key_' + '_'.join(self.key))
        return [unique, *self.indexes]


def _ix(*fields: str) -> IndexModel:
    return IndexModel([(f.lstrip('-'), DESCENDING if f.startswith('-') else ASCENDING)
                       for f in fields])


SPECS: dict[type[BaseModel], Spec] = {s.model: s for s in (
    Spec('intel_source', Source, ('key',)),
    Spec('intel_item', Item, ('item_id',),
         (_ix('-published_at'), _ix('kind', '-published_at'), _ix('story_id'), _ix('tickers'))),
    Spec('intel_youtube', YoutubeVideo, ('video_id',), (_ix('status', 'published_at'),)),
    Spec('intel_story', Story, ('story_id',), (_ix('-last_seen'), _ix('primary_theme_id'))),
    Spec('intel_theme', Theme, ('theme_id',), (_ix('status', '-last_active'),)),
    Spec('intel_theme_metric', ThemeMetric, ('theme_id', 'period', 'ts')),
    Spec('intel_call', Call, ('theme_id', 'trade_date', 'direction'), (_ix('trade_date'),)),
    Spec('intel_alert', Alert, ('alert_id',)),
    Spec('intel_state', StageState, ('name',)),
    Spec('intel_llm_usage', LlmUsage, ('date', 'model', 'purpose')),
)}


def ensure_indexes(db: Database) -> None:
    for spec in SPECS.values():
        db[spec.name].create_indexes(spec.all_indexes())
