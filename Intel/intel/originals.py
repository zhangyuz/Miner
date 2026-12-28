from __future__ import annotations

from enum import Enum
from typing import Annotated, Any

from pydantic import Field

from intel.contracts import Contract, UtcDatetime


class OriginalPart(str, Enum):
    ENTRY = 'entry'
    TRANSCRIPT = 'transcript'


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


class Reading(Contract):
    source_key: str
    since: UtcDatetime
    until: UtcDatetime
