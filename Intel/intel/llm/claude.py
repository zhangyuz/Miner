"""- Not ``messages.parse()``: it raises on a refusal or a cut answer before ``stop_reason`` and the usage can be read.
- Requests that cost money are sent once, because the API has no idempotency key. After a lost reply a conservative
  estimate is booked, so that the daily caps keep binding.
- A reply that is no message comes back as text, as None or without a usage, or raises a ``ValueError``.
- Haiku rejects ``fallbacks``.
- ``budget_tokens`` and disabled thinking are 400s on Haiku and Opus 5.5.
"""
from __future__ import annotations

import base64
import json
import logging
import os
from collections.abc import Sequence
from datetime import datetime
from typing import Any

import anthropic
from anthropic import transform_schema
from pydantic import BaseModel, ValidationError
from pymongo.database import Database

from intel.config import HAIKU, PURPOSES, IntelSettings
from intel.contracts import utcnow
from intel.llm import quota
from intel.llm.base import LlmResult, Outcome, Picture, Purpose, T, TokenUsage

log = logging.getLogger(__name__)

EFFORT = {
    'annotate': 'low', 'theme_name': 'medium',
    'theme_assign': 'medium', 'brief': 'medium', 'video_summary': 'medium', 'day_summary': 'medium',
    'digest': 'low', 'views': 'medium', 'hot_spots': 'medium',
}
MAX_TOKENS = {
    'annotate': 2048, 'theme_name': 4096,
    'theme_assign': 8192, 'brief': 16000, 'video_summary': 16000, 'day_summary': 16000,
    'digest': 64000, 'views': 32000, 'hot_spots': 16000,
}
TIMEOUT_S = {
    'annotate': 60.0, 'theme_name': 180.0, 'theme_assign': 180.0,
    'brief': 420.0, 'video_summary': 420.0, 'day_summary': 90.0, 'digest': 240.0, 'views': 180.0,
    'hot_spots': 120.0,
}

API_KEY_ENV = 'ANTHROPIC_API_KEY'
FALLBACK_BETA = 'server-side-fallback-2026-07-01'
_TRUNCATED = ('max_tokens', 'model_context_window_exceeded')
REQUEST_OVERHEAD_TOKENS = 64
PICTURE_TOKENS = 4784
_REJECTED = (400, 413, 422)
_NO_CREDITS = ('credit balance is too low', 'reached your specified api usage limits')
_NO_MESSAGE = (ValueError, AttributeError)


def _system(text: str) -> list[dict]:
    return [{'type': 'text', 'text': text, 'cache_control': {'type': 'ephemeral'}}]


def _format(schema: type[BaseModel]) -> dict:
    return {'type': 'json_schema', 'schema': transform_schema(schema)}


def _usage(usage: Any) -> TokenUsage:
    return TokenUsage(input_tokens=usage.input_tokens, output_tokens=usage.output_tokens,
                      cache_read_tokens=usage.cache_read_input_tokens or 0,
                      cache_write_tokens=usage.cache_creation_input_tokens or 0)


def _usage_by_model(usage: Any, requested: str) -> dict[str, TokenUsage]:
    iterations = getattr(usage, 'iterations', None)
    if not iterations:
        return {requested: _usage(usage)}
    out: dict[str, TokenUsage] = {}
    for entry in iterations:
        model = getattr(entry, 'model', None) or requested
        out[model] = out.get(model, TokenUsage()) + _usage(entry)
    return out


def _final_text(content: Sequence[Any]) -> str:
    start = 0
    for i, block in enumerate(content):
        if block.type == 'fallback':
            start = i + 1
    return ''.join(block.text for block in content[start:] if block.type == 'text')


def _classify(message: Any, schema: type[T]) -> tuple[Outcome, T | None, str]:
    stop = message.stop_reason
    if stop == 'refusal':
        category = getattr(message.stop_details, 'category', None)
        return Outcome.REFUSED, None, f'refusal ({category or "uncategorised"})'
    if stop in _TRUNCATED:
        return Outcome.TRUNCATED, None, f'stop_reason {stop}'
    try:
        return Outcome.OK, schema.model_validate_json(_final_text(message.content)), ''
    except ValidationError as exc:
        return Outcome.FAILED, None, f'invalid output (stop_reason {stop}): {exc.error_count()} errors'


def _content(prompt: str, pictures: Sequence[Picture]) -> list[dict]:
    return [*({'type': 'image', 'source': {'type': 'base64', 'media_type': p.media_type,
                                           'data': base64.b64encode(p.body).decode()}} for p in pictures),
            {'type': 'text', 'text': prompt}]


def _upper_bound_usage(params: dict, prompt: str, pictures: int) -> TokenUsage:
    body = json.dumps({**params, 'messages': prompt}, ensure_ascii=False, default=str).encode()
    return TokenUsage(input_tokens=len(body) + REQUEST_OVERHEAD_TOKENS + pictures * PICTURE_TOKENS,
                      output_tokens=params['max_tokens'])


def _retry_after(exc: anthropic.APIStatusError) -> float | None:
    try:
        return float(exc.response.headers.get('retry-after', ''))
    except ValueError:
        return None


def _without_credits(exc: anthropic.APIStatusError) -> bool:
    return exc.type == 'billing_error' or any(said in str(exc.body).lower() for said in _NO_CREDITS)


def _api_failure(exc: Exception) -> tuple[Outcome, str]:
    if isinstance(exc, (anthropic.RateLimitError, anthropic.OverloadedError)):
        return Outcome.RATE_LIMITED, f'{exc.status_code} {exc.type or ""}'.strip()
    if isinstance(exc, anthropic.APIStatusError):
        error = f'{exc.status_code} {exc.type or ""}'.strip()
        if _without_credits(exc):
            return Outcome.NO_ANSWER, f'{error}: no API credits left; see Billing and Limits in the Claude Console'
        return Outcome.FAILED if exc.status_code in _REJECTED else Outcome.NO_ANSWER, error
    if isinstance(exc, anthropic.APIConnectionError):
        return Outcome.NO_ANSWER, f'connection error: {type(exc).__name__}'
    return Outcome.NO_ANSWER, f'client error: {type(exc).__name__}'


class ClaudeClient:
    def __init__(self, db: Database, settings: IntelSettings):
        self._db = db
        self._llm = settings.llm
        self._sdk = anthropic.Anthropic(max_retries=0) if os.environ.get(API_KEY_ENV) else None
        self._backoff = quota.Backoff()

    @property
    def available(self) -> bool:
        return self._sdk is not None

    def _gate(self, purpose: str, now: datetime) -> tuple[Outcome, str] | None:
        if purpose not in PURPOSES:
            raise ValueError(f'unknown LLM purpose {purpose!r}')
        if not self.available:
            return Outcome.UNAVAILABLE, f'{API_KEY_ENV} not set'
        until = self._backoff.blocked_until(getattr(self._llm.models, purpose), now)
        if until is not None:
            return Outcome.RATE_LIMITED, f'backing off until {until.isoformat()}Z'
        cap = getattr(self._llm.daily_usd_caps, purpose)
        if quota.spent_today(self._db, purpose, now) >= cap:
            return Outcome.OVER_BUDGET, f'daily cap {cap} USD reached'
        cap = self._llm.monthly_usd_cap
        if quota.spent_this_month(self._db, now) >= cap:
            return Outcome.OVER_BUDGET, f'monthly cap {cap} USD reached'
        return None

    def _rate_limited(self, model: str, exc: anthropic.AnthropicError, now: datetime) -> None:
        if isinstance(exc, (anthropic.RateLimitError, anthropic.OverloadedError)):
            self._backoff.hit(model, now, _retry_after(exc))

    def generate(self, purpose: Purpose, schema: type[T], prompt: str, *, system: str,
                 pictures: Sequence[Picture] = ()) -> LlmResult[T]:
        now = utcnow()
        blocked = self._gate(purpose, now)
        if blocked:
            return LlmResult(blocked[0], error=blocked[1])
        model = getattr(self._llm.models, purpose)
        params = {'model': model, 'max_tokens': MAX_TOKENS[purpose], 'system': _system(system),
                  'messages': [{'role': 'user', 'content': _content(prompt, pictures)}],
                  'output_config': {'effort': EFFORT[purpose], 'format': _format(schema)}}
        fallback = {} if model == HAIKU else {'betas': [FALLBACK_BETA], 'fallbacks': 'default'}
        try:
            message = self._sdk.beta.messages.create(**params, **fallback, timeout=TIMEOUT_S[purpose])
            used = _usage_by_model(message.usage, model)
        except (anthropic.APIConnectionError, *_NO_MESSAGE) as exc:
            most = _upper_bound_usage(params, prompt, len(pictures))
            usd = quota.record(self._db, purpose, model, most, calls=1, now=now, estimated=True)
            outcome, error = _api_failure(exc)
            log.warning('llm %s on %s: %s (booked %.4f USD estimate)', purpose, model, error, usd,
                        exc_info=isinstance(exc, _NO_MESSAGE))
            return LlmResult(outcome, model=model, error=error, usd=usd)
        except anthropic.AnthropicError as exc:
            self._rate_limited(model, exc, now)
            outcome, error = _api_failure(exc)
            log.warning('llm %s on %s: %s', purpose, model, error)
            return LlmResult(outcome, model=model, error=error)
        usage, usd = TokenUsage(), 0.0
        for i, (ran, part) in enumerate(used.items()):
            usage += part
            usd += quota.record(self._db, purpose, ran, part, calls=int(i == 0), now=now)
        outcome, value, error = _classify(message, schema)
        return LlmResult(outcome, value=value, model=message.model, error=error, usage=usage, usd=usd)
