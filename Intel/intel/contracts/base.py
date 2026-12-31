from __future__ import annotations

import re
from datetime import datetime, timezone
from enum import StrEnum
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field


class Stance(StrEnum):
    BULLISH = 'bullish'
    BEARISH = 'bearish'
    NEUTRAL = 'neutral'
    MIXED = 'mixed'


def _naive_utc(value: datetime) -> datetime:
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    return value.replace(microsecond=value.microsecond // 1000 * 1000)


def utcnow() -> datetime:
    return _naive_utc(datetime.now(timezone.utc))


UtcDatetime = Annotated[datetime, AfterValidator(_naive_utc)]
_SYMBOL = re.compile(r'[A-Z][A-Z0-9.\-]{0,6}')


def _symbol(value: str) -> str:
    sym = value.strip().lstrip('$').upper()
    if not _SYMBOL.fullmatch(sym):
        raise ValueError(f'not a ticker symbol: {value!r}')
    return sym


Symbol = Annotated[str, AfterValidator(_symbol)]
TradeDate = Annotated[str, Field(pattern=r'^\d{8}$')]
ThemeId = Annotated[str, Field(pattern=r'^th_[0-9a-f]{12}$')]
StoryId = Annotated[str, Field(pattern=r'^st_[0-9a-f]{12}$')]


class Contract(BaseModel):
    model_config = ConfigDict(extra='forbid', use_enum_values=True, validate_default=True)
