from __future__ import annotations

import json
from enum import Enum
from typing import Annotated, Any

import bson
from pydantic import Field, field_validator

from intel.contracts import Contract, UtcDatetime


class OriginalPart(str, Enum):
    ENTRY = 'entry'
    TRANSCRIPT = 'transcript'
    PAGE = 'page'


def page_id(url: str) -> str:
    return f'page:{url}'


class Original(Contract):
    item_id: Annotated[str, Field(min_length=1)]
    part: OriginalPart = OriginalPart.ENTRY
    source_key: str
    fetched_at: UtcDatetime
    published_at: UtcDatetime | None = None
    author_id: str = ''
    author: str = ''
    author_name: str = ''
    title: str = ''
    text: str = ''
    url: str = ''
    lang: str = ''
    version: str = ''
    raw: dict[str, Any] = {}

    @field_validator('raw')
    @classmethod
    def _storable(cls, raw: dict[str, Any]) -> dict[str, Any]:
        try:
            bson.encode(raw)
        except (OverflowError, ValueError, bson.errors.BSONError):
            return {'json': json.dumps(raw, default=str)}
        return raw


class Reach(Contract):
    item_id: Annotated[str, Field(min_length=1)]
    read_at: UtcDatetime
    likes: int
    reposts: int
    replies: int
    quotes: int
    views: int | None = None


class Reading(Contract):
    source_key: str
    since: UtcDatetime
    until: UtcDatetime
