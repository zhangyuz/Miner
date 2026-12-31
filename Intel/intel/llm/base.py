from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Generic, Literal, Protocol, TypeVar, get_args, runtime_checkable

from pydantic import BaseModel, ConfigDict

from intel.config import PURPOSES

Purpose = Literal['annotate', 'theme_name', 'theme_assign', 'brief',
                  'video_summary', 'day_summary', 'digest', 'views', 'hot_spots']
assert set(get_args(Purpose)) == set(PURPOSES), 'Purpose literal out of sync with LlmModels'

T = TypeVar('T', bound=BaseModel)


class Answer(BaseModel):
    model_config = ConfigDict(extra='forbid')


class Outcome(StrEnum):
    OK = 'ok'
    REFUSED = 'refused'
    TRUNCATED = 'truncated'
    RATE_LIMITED = 'rate_limited'
    OVER_BUDGET = 'over_budget'
    FAILED = 'failed'
    UNAVAILABLE = 'unavailable'
    NO_ANSWER = 'no_answer'


MUST_WAIT = (Outcome.OVER_BUDGET, Outcome.RATE_LIMITED, Outcome.UNAVAILABLE)


@dataclass(frozen=True)
class TokenUsage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    def __add__(self, other: TokenUsage) -> TokenUsage:
        return TokenUsage(self.input_tokens + other.input_tokens,
                          self.output_tokens + other.output_tokens,
                          self.cache_read_tokens + other.cache_read_tokens,
                          self.cache_write_tokens + other.cache_write_tokens)


@dataclass(frozen=True)
class LlmResult(Generic[T]):
    outcome: Outcome
    value: T | None = None
    model: str = ''
    error: str = ''
    usage: TokenUsage | None = None
    usd: float = 0.0

    @property
    def ok(self) -> bool:
        return self.outcome == Outcome.OK

    @property
    def problem(self) -> str:
        return '' if self.ok else f'{self.outcome}: {self.error}'

    @property
    def answered(self) -> bool:
        return self.usage is not None


def escape_untrusted(text: str) -> str:
    return text.replace('<', '&lt;').replace('>', '&gt;')


@dataclass(frozen=True)
class Picture:
    media_type: str
    body: bytes


@runtime_checkable
class LLMClient(Protocol):
    @property
    def available(self) -> bool:
        ...

    def generate(self, purpose: Purpose, schema: type[T], prompt: str, *, system: str,
                 pictures: Sequence[Picture] = ()) -> LlmResult[T]:
        ...
