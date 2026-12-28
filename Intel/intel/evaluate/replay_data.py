from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from intel.contracts import Symbol
from intel.ingest.gdelt import VolumePoint, build_query

REPLAY_THEMES = Path(__file__).with_name('replay_themes.json')
MIN_BASKET, MAX_BASKET = 5, 15
MAX_KEYWORDS = 3


class ReplayTheme(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)
    key: str = Field(pattern=r'^[a-z0-9_]+$')
    name_zh: str
    name_en: str
    polarity: Literal[1, -1]
    keywords: list[str] = Field(min_length=1, max_length=MAX_KEYWORDS)
    dropped_keywords: list[str] = []
    basket: list[Symbol] = Field(min_length=MIN_BASKET, max_length=MAX_BASKET)

    @model_validator(mode='after')
    def _distinct_symbols(self) -> ReplayTheme:
        if len(set(self.basket)) != len(self.basket):
            raise ValueError(f'{self.key}: basket repeats a symbol')
        return self


class ReplayPlan(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)
    version: int
    fetch_start: date
    fit_start: date
    check_start: date
    break_start: date
    end: date
    themes: list[ReplayTheme] = Field(min_length=1)

    @model_validator(mode='after')
    def _ordered_and_distinct(self) -> ReplayPlan:
        if not self.fetch_start < self.fit_start < self.check_start < self.break_start < self.end:
            raise ValueError('dates must be fetch_start < fit_start < check_start < break_start < end')
        keys = [t.key for t in self.themes]
        if len(set(keys)) != len(keys):
            raise ValueError('theme keys repeat')
        for theme in self.themes:
            build_query(theme.keywords)
        return self


def load_plan(path: Path | str = REPLAY_THEMES) -> ReplayPlan:
    return ReplayPlan.model_validate(json.loads(Path(path).read_text()))


def theme_id(key: str) -> str:
    return 'th_' + hashlib.sha256(key.encode()).hexdigest()[:12]


PointSource = Literal['api', 'articles', 'articles-wide']


@dataclass
class Fetched:
    points: dict[str, list[VolumePoint]] = field(default_factory=dict)
    missing: list[str] = field(default_factory=list)
    source: PointSource = 'articles'


def write_whole(path: Path, text: str) -> None:
    fresh = path.with_suffix('.new')
    fresh.write_text(text)
    os.replace(fresh, path)


def write_points(path: Path | str, fetched: Fetched) -> None:
    body = {'source': fetched.source,
            'points': {key: [[p.ts.isoformat(), p.value, p.norm] for p in pts] for key, pts in fetched.points.items()},
            'missing': fetched.missing}
    write_whole(Path(path), json.dumps(body))


def read_points(path: Path | str) -> Fetched:
    body = json.loads(Path(path).read_text())
    points = {key: [VolumePoint(datetime.fromisoformat(ts), value, norm) for ts, value, norm in rows]
              for key, rows in body['points'].items()}
    return Fetched(points=points, missing=list(body['missing']), source=body.get('source', 'api'))
