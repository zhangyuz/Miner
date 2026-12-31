from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import Field, model_validator

from intel.contracts.base import Contract, StoryId, UtcDatetime
from intel.contracts.items import Desk


class AlertKind(StrEnum):
    BREAKING = 'breaking'
    STAGE_CHANGE = 'stage_change'
    RISE = 'rise'
    FADE = 'fade'
    HEALTH = 'health'
    BRIEF = 'brief'
    DIGEST = 'digest'
    NEW_THEME = 'new_theme'
    VIDEO = 'video'


def alert_id(kind: str, ref_id: str) -> str:
    return f'{kind}:{ref_id}'


ReportKind = Literal['premarket', 'close']


class Brief(Contract):
    kind: ReportKind
    day: Annotated[str, Field(pattern=r'^\d{4}-\d{2}-\d{2}$')]
    created_at: UtcDatetime
    subject: str
    text: str
    story_ids: list[StoryId] = []
    titles: list[str] = []


class AlertUpdate(Contract):
    at: UtcDatetime
    text: str


class Alert(Contract):
    alert_id: str
    kind: AlertKind
    ref_id: str
    created_at: UtcDatetime
    status: Literal['pending', 'sent', 'failed'] = 'pending'
    sent_at: UtcDatetime | None = None
    channels: list[str] = []
    mailed_to: list[str] = []
    subject: str = ''
    body: str = ''
    verdicts: list[str] = []
    views: dict[Desk, list[str]] = {}
    parts_sent: int = 0
    updates: list[AlertUpdate] = []
    last_error: str = ''

    @model_validator(mode='after')
    def _consistent(self) -> Alert:
        if (self.status == 'sent') != (self.sent_at is not None):
            raise ValueError('sent_at is required exactly when status is sent')
        return self
