"""Claude adapter for ``LLMClient`` on the official ``anthropic`` SDK.

- Credentials: the zero-arg ``anthropic.Anthropic()`` when ``ANTHROPIC_API_KEY`` is set; otherwise the
  client is unavailable and every call returns ``Outcome.UNAVAILABLE`` without touching the network.
- Structured output: ``output_config.format`` built by the SDK's own ``transform_schema`` (the body
  ``messages.parse()`` sends). Not ``parse()`` itself: it validates text inside its response parser, so
  a refusal or a ``max_tokens`` cut would raise before ``stop_reason`` could be read and its usage would
  be lost. Here ``stop_reason`` is checked first, then the final text is validated.
- Synchronous calls go through the beta endpoint with the server-side refusal fallback
  (``fallbacks="default"``); the Batches API rejects ``fallbacks`` so batch requests never carry it.
- Thinking: never sent (adaptive by default on Haiku/Opus 5.5; ``budget_tokens`` and ``disabled`` are
  400s there); depth comes from ``output_config.effort`` per purpose.
- The stable system prompt carries the cache breakpoint; the volatile item/prompt is the user turn.
- Requests that cost money (messages, batch create) are sent once: the API takes no idempotency key,
  so an SDK resend after a timeout could be billed twice. Reads (retrieve, results, list) keep the SDK
  retries. 429/529 surface as ``rate_limited``; this client then backs off that model for its life.
- A lost reply (timeout, dropped connection) may still be billed: a conservative estimate is booked so
  the daily caps keep binding.
- A batch create is recorded before it is sent (``LlmBatch`` status ``submitting``), so a lost reply, a server
  error or a crash leaves its items in flight; only a refusal (4xx, 529) frees them at once. The batch the
  server may have made is looked for among the batches created since that we have no record of, by creation
  time and request count, at once and on every collect run. It is adopted only when it fits one such
  submission and that one fits nothing else; when no batch fits and none can appear any more, the items go
  back to the queue.
"""
from __future__ import annotations

import json
import logging
import os
import uuid
from collections import Counter
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from itertools import takewhile
from typing import Any

import anthropic
from anthropic import transform_schema
from pydantic import BaseModel, ValidationError
from pymongo.database import Database

from intel.config import PURPOSES, IntelSettings
from intel.contracts import Item, LlmBatch, utcnow
from intel.llm import prompts, quota
from intel.llm.base import (BatchCollect, BatchSubmit, ItemAnnotation, LlmResult, Outcome, Purpose, T,
                            TokenUsage, decode_custom_id, encode_custom_id)
from intel.llm.schemas import AnnotationOut, to_annotation
from intel.store import SPECS, find, get, insert_new, set_fields

log = logging.getLogger(__name__)

API_KEY_ENV = 'ANTHROPIC_API_KEY'
FALLBACK_BETA = 'server-side-fallback-2026-07-01'
ANNOTATE: Purpose = 'annotate'
_OPEN = ('submitting', 'in_progress', 'ended')
_TRUNCATED = ('max_tokens', 'model_context_window_exceeded')
_CAPACITY_OR_SERVER_ERROR_TYPES = ('rate_limit_error', 'overloaded_error', 'api_error', 'timeout_error')
REQUEST_OVERHEAD_TOKENS = 64
BATCHES_PER_PAGE = 100
BATCH_CLOCK_SKEW = timedelta(minutes=2)


def _system(text: str) -> list[dict]:
    return [{'type': 'text', 'text': text, 'cache_control': {'type': 'ephemeral'}}]


def _format(schema: type[BaseModel]) -> dict:
    return {'type': 'json_schema', 'schema': transform_schema(schema)}


def _usage(usage: Any) -> TokenUsage:
    return TokenUsage(input_tokens=usage.input_tokens, output_tokens=usage.output_tokens,
                      cache_read_tokens=usage.cache_read_input_tokens or 0,
                      cache_write_tokens=usage.cache_creation_input_tokens or 0)


def _usage_by_model(usage: Any, requested: str) -> dict[str, TokenUsage]:
    """Usage per model that ran. With ``usage.iterations`` (e.g. a server-side fallback) every
    entry is counted under its own model (the requested one when it names none)."""
    iterations = getattr(usage, 'iterations', None)
    if not iterations:
        return {requested: _usage(usage)}
    out: dict[str, TokenUsage] = {}
    for entry in iterations:
        model = getattr(entry, 'model', None) or requested
        out[model] = out.get(model, TokenUsage()) + _usage(entry)
    return out


def _final_text(content: Sequence[Any]) -> str:
    """Text of the model that finished: everything after the last ``fallback`` block."""
    start = 0
    for i, block in enumerate(content):
        if block.type == 'fallback':
            start = i + 1
    return ''.join(block.text for block in content[start:] if block.type == 'text')


def _classify(message: Any, schema: type[T]) -> tuple[Outcome, T | None, str, str | None]:
    """(outcome, value, error, refusal category) of one response; stop_reason before content."""
    stop = message.stop_reason
    if stop == 'refusal':
        details = getattr(message, 'stop_details', None)
        category = getattr(details, 'category', None) if details is not None else None
        return Outcome.REFUSED, None, f'refusal ({category or "uncategorised"})', category
    if stop in _TRUNCATED:
        return Outcome.TRUNCATED, None, f'stop_reason {stop}', None
    try:
        return Outcome.OK, schema.model_validate_json(_final_text(message.content)), '', None
    except ValidationError as exc:
        return Outcome.FAILED, None, f'invalid output (stop_reason {stop}): {exc.error_count()} errors', None


def _upper_bound_usage(params: dict) -> TokenUsage:
    """Conservative token estimate of one request: a token covers at least one byte of the request
    body, and output (thinking included) stops at ``max_tokens``."""
    body = json.dumps(params, ensure_ascii=False, default=str).encode()
    return TokenUsage(input_tokens=len(body) + REQUEST_OVERHEAD_TOKENS,
                      output_tokens=params['max_tokens'])


def _request_count(batch: Any) -> int:
    counts = batch.request_counts
    return counts.processing + counts.succeeded + counts.errored + counts.canceled + counts.expired


def _naive_utc(value: datetime) -> datetime:
    return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value


def _retry_after(exc: anthropic.APIStatusError) -> float | None:
    try:
        return float(exc.response.headers.get('retry-after', ''))
    except ValueError:
        return None


def _without_credits(exc: anthropic.APIStatusError) -> bool:
    return exc.type == 'billing_error' or 'credit balance is too low' in str(exc.body).lower()


def _api_failure(exc: anthropic.AnthropicError) -> tuple[Outcome, str]:
    if isinstance(exc, (anthropic.RateLimitError, anthropic.OverloadedError)):
        return Outcome.RATE_LIMITED, f'{exc.status_code} {exc.type or ""}'.strip()
    if isinstance(exc, anthropic.APIStatusError):
        advice = ': no API credits left; add some under Billing in the Claude Console' if _without_credits(exc) else ''
        return Outcome.FAILED, f'{exc.status_code} {exc.type or ""}'.strip() + advice
    if isinstance(exc, anthropic.APIConnectionError):
        return Outcome.FAILED, f'connection error: {type(exc).__name__}'
    return Outcome.FAILED, f'client error: {type(exc).__name__}'


def _refused(exc: anthropic.AnthropicError) -> bool:
    """Whether the server certainly did not do what was asked."""
    return isinstance(exc, anthropic.APIStatusError) and (
        exc.status_code < 500 or isinstance(exc, anthropic.OverloadedError))


class ClaudeClient:
    """``LLMClient`` on Claude. ``sdk`` is injected in tests; production builds it from the env."""

    def __init__(self, db: Database, settings: IntelSettings, sdk: Any | None = None):
        if sdk is None and os.environ.get(API_KEY_ENV):
            runtime = settings.llm_runtime
            sdk = anthropic.Anthropic(timeout=runtime.request_timeout_s,
                                      max_retries=runtime.sdk_max_retries)
        self._db = db
        self._settings = settings
        self._sdk = sdk
        self._posting = sdk.with_options(max_retries=0) if sdk is not None else None
        self._backoff = quota.Backoff(settings)

    @property
    def available(self) -> bool:
        return self._sdk is not None

    def _gate(self, purpose: str, now: datetime) -> tuple[Outcome, str] | None:
        """Why no request may be sent now, or None. Purpose errors are programming errors."""
        if purpose not in PURPOSES:
            raise ValueError(f'unknown LLM purpose {purpose!r}')
        if not self.available:
            return Outcome.UNAVAILABLE, f'{API_KEY_ENV} not set'
        until = self._backoff.blocked_until(self._settings.llm.model_for(purpose), now)
        if until is not None:
            return Outcome.RATE_LIMITED, f'backing off until {until.isoformat()}Z'
        if quota.over_cap(self._db, self._settings, purpose, now):
            return Outcome.OVER_BUDGET, f'daily cap {self._settings.llm.cap_for(purpose)} USD reached'
        return None

    def _rate_limited(self, model: str, exc: anthropic.AnthropicError, now: datetime) -> None:
        if isinstance(exc, (anthropic.RateLimitError, anthropic.OverloadedError)):
            self._backoff.hit(model, now, _retry_after(exc))

    def generate(self, purpose: Purpose, schema: type[T], prompt: str, *,
                 system: str) -> LlmResult[T]:
        now = utcnow()
        blocked = self._gate(purpose, now)
        if blocked:
            return LlmResult(blocked[0], error=blocked[1])
        rt = self._settings.llm_runtime
        model = self._settings.llm.model_for(purpose)
        params = {'model': model, 'max_tokens': rt.max_tokens[purpose], 'system': _system(system),
                  'messages': [{'role': 'user', 'content': prompt}],
                  'output_config': {'effort': rt.effort[purpose], 'format': _format(schema)}}
        try:
            message = self._posting.beta.messages.create(
                **params, betas=[FALLBACK_BETA], fallbacks='default', timeout=rt.timeout_s[purpose])
        except anthropic.APIConnectionError as exc:
            usd = quota.record_estimate(self._db, self._settings, purpose, model,
                                        _upper_bound_usage(params), calls=1, batch=False, now=now)
            _, error = _api_failure(exc)
            log.warning('llm %s on %s: %s (booked %.4f USD estimate)', purpose, model, error, usd)
            return LlmResult(Outcome.FAILED, model=model, error=error, usd=usd)
        except anthropic.AnthropicError as exc:
            self._rate_limited(model, exc, now)
            outcome, error = _api_failure(exc)
            log.warning('llm %s on %s: %s', purpose, model, error)
            return LlmResult(outcome, model=model, error=error)
        usage, usd = TokenUsage(), 0.0
        for i, (ran, part) in enumerate(_usage_by_model(message.usage, model).items()):
            usage += part
            usd += quota.record(self._db, self._settings, purpose, ran, part, calls=int(i == 0),
                                batch=False, now=now)
        outcome, value, error, category = _classify(message, schema)
        return LlmResult(outcome, value=value, model=message.model, error=error,
                         refusal_category=category, usage=usage, usd=usd)

    def summarize(self, purpose: Purpose, schema: type[T], text: str, *,
                  system: str = prompts.SUMMARY_SYSTEM) -> LlmResult[T]:
        return self.generate(purpose, schema, prompts.summarize_user(text), system=system)

    def _annotate_params(self, item: Item, model: str) -> dict:
        rt = self._settings.llm_runtime
        return {'model': model, 'max_tokens': rt.max_tokens[ANNOTATE],
                'system': _system(prompts.ANNOTATE_SYSTEM),
                'messages': [{'role': 'user', 'content': prompts.annotate_user(item)}],
                'output_config': {'effort': rt.effort[ANNOTATE], 'format': _format(AnnotationOut)}}

    def _open_batches(self) -> list[LlmBatch]:
        return find(self._db, LlmBatch, {'purpose': ANNOTATE, 'status': {'$in': list(_OPEN)}},
                    sort=[('submitted_at', 1)])

    def in_flight(self) -> set[str]:
        return {decode_custom_id(cid) for batch in self._open_batches() for cid in batch.custom_ids}

    def in_flight_since(self) -> datetime | None:
        return next((batch.submitted_at for batch in self._open_batches()), None)

    def submit_annotations(self, items: Sequence[Item]) -> BatchSubmit:
        """Filter first, then gate: nothing to send is OK whatever the budget (same as FakeLLM)."""
        now = utcnow()
        model = self._settings.llm.model_for(ANNOTATE)
        flying = self.in_flight()
        requests, item_ids, skipped, failed = [], [], [], []
        for item in items:
            if item.item_id in flying:
                skipped.append(item.item_id)
                continue
            if item.item_id in item_ids:
                continue
            custom_id = encode_custom_id(item.item_id)
            if custom_id is None:
                failed.append(ItemAnnotation(item.item_id, Outcome.FAILED,
                                             error='item_id too long for a batch custom_id'))
                continue
            requests.append({'custom_id': custom_id, 'params': self._annotate_params(item, model)})
            item_ids.append(item.item_id)
        if not requests:
            return BatchSubmit(Outcome.OK, in_flight=tuple(skipped), failed=tuple(failed))
        blocked = self._gate(ANNOTATE, now)
        if blocked:
            return BatchSubmit(blocked[0], in_flight=tuple(skipped), failed=tuple(failed),
                               error=blocked[1])
        submission = LlmBatch(batch_id=f'submit:{uuid.uuid4().hex}', purpose=ANNOTATE, model=model,
                              custom_ids=[r['custom_id'] for r in requests], submitted_at=now,
                              status='submitting')
        insert_new(self._db, [submission])
        try:
            batch = self._posting.messages.batches.create(requests=requests)
        except anthropic.AnthropicError as exc:
            outcome, error = _api_failure(exc)
            log.warning('llm batch submit on %s: %s', model, error)
            if not _refused(exc):
                return self._lost_submit(submission, requests, item_ids, skipped, failed, exc)
            self._forget(submission)
            self._rate_limited(model, exc, now)
            return BatchSubmit(outcome, in_flight=tuple(skipped), failed=tuple(failed), error=error)
        log.info('llm batch %s submitted: %d items on %s', batch.id, len(requests), model)
        self._identify(submission, batch.id)
        return BatchSubmit(Outcome.OK, batch_id=batch.id, item_ids=tuple(item_ids),
                           in_flight=tuple(skipped), failed=tuple(failed))

    def _identify(self, submission: LlmBatch, batch_id: str) -> None:
        insert_new(self._db, [LlmBatch(batch_id=batch_id, purpose=submission.purpose, model=submission.model,
                                       custom_ids=submission.custom_ids, submitted_at=submission.submitted_at,
                                       usage_booked_at=submission.usage_booked_at)])
        self._forget(submission)

    def _forget(self, submission: LlmBatch) -> None:
        self._db[SPECS[LlmBatch].name].delete_one({'batch_id': submission.batch_id, 'status': 'submitting'})

    def _lost_submit(self, submission: LlmBatch, requests: list[dict], item_ids: list[str], skipped: list[str],
                     failed: list[ItemAnnotation], exc: anthropic.AnthropicError) -> BatchSubmit:
        """A batch create that may have made a batch we were not told about: look for it, so its items are not
        sent (and billed) twice. With no reply at all its estimate is booked; after a server error the batch
        books its real usage if it turns up."""
        if isinstance(exc, anthropic.APIConnectionError):
            sent_at = submission.submitted_at
            estimate = sum((_upper_bound_usage(r['params']) for r in requests), TokenUsage())
            quota.record_estimate(self._db, self._settings, ANNOTATE, submission.model, estimate,
                                  calls=len(requests), batch=True, now=sent_at)
            set_fields(self._db, LlmBatch, {'batch_id': submission.batch_id}, usage_booked_at=sent_at)
        batch_id = self._resolve_submissions()[0].get(submission.batch_id)
        if batch_id:
            return BatchSubmit(Outcome.OK, batch_id=batch_id, item_ids=tuple(item_ids),
                               in_flight=tuple(skipped), failed=tuple(failed))
        return BatchSubmit(Outcome.FAILED, in_flight=(*skipped, *item_ids), failed=tuple(failed),
                           error=_api_failure(exc)[1])

    def _resolve_submissions(self) -> tuple[dict[str, str], str]:
        """Settle the submissions whose batch id we never learned. Returns those that found their batch (submission
        id -> batch id) and why the batch list could not be read ('' when it was).
        One that no batch fits is forgotten (its items are free again) once the server can no longer
        make its batch. The others stay open: the batch list could not be read, the batch may still appear, or
        more than one batch or submission fits."""
        lost = find(self._db, LlmBatch, {'purpose': ANNOTATE, 'status': 'submitting'}, sort=[('submitted_at', 1)])
        if not lost:
            return {}, ''
        oldest = lost[0].submitted_at - BATCH_CLOCK_SKEW
        try:
            recent = list(takewhile(lambda b: _naive_utc(b.created_at) >= oldest,
                                    self._sdk.messages.batches.list(limit=BATCHES_PER_PAGE)))
        except anthropic.AnthropicError as exc:
            error = _api_failure(exc)[1]
            log.warning('llm batch list failed: %s', error)
            return {}, error
        known = {rec.batch_id for rec in find(self._db, LlmBatch,
                                              {'batch_id': {'$in': [b.id for b in recent]}})}
        fitting = {rec.batch_id: [b.id for b in recent if b.id not in known and self._fits(rec, b)] for rec in lost}
        claims = Counter(batch_id for ids in fitting.values() for batch_id in ids)
        may_still_appear = utcnow() - self._creation_window()
        out: dict[str, str] = {}
        for rec in lost:
            ids = fitting[rec.batch_id]
            if not ids and rec.submitted_at >= may_still_appear:
                log.info('llm batch %s: no batch found yet', rec.batch_id)
            elif not ids:
                log.warning('llm batch %s: no batch found, %d items requeued', rec.batch_id, len(rec.custom_ids))
                self._forget(rec)
            elif len(ids) == 1 and claims[ids[0]] == 1:
                log.info('llm batch %s adopted for %s: %d items', ids[0], rec.batch_id, len(rec.custom_ids))
                self._identify(rec, ids[0])
                out[rec.batch_id] = ids[0]
            else:
                log.warning('llm batch %s: ambiguous among %s', rec.batch_id, ids)
        return out, ''

    def _creation_window(self) -> timedelta:
        """How long after its submission a batch can still be created, by the server's clock."""
        return timedelta(seconds=self._settings.llm_runtime.request_timeout_s) + BATCH_CLOCK_SKEW

    def _fits(self, submission: LlmBatch, batch: Any) -> bool:
        after = _naive_utc(batch.created_at) - submission.submitted_at
        return (_request_count(batch) == len(submission.custom_ids)
                and -BATCH_CLOCK_SKEW <= after <= self._creation_window())

    def collect_annotations(self) -> list[BatchCollect]:
        """Deliver every ended, un-acked batch (at least once) and poll running ones.

        Each batch is handled on its own: an unexpected error (Mongo, an unpriced model) is logged
        on that batch, which stays open and is retried next run, and the run moves on; only a 429/529
        ends the run early. Submissions that should be settled by now and cannot be come first.
        """
        if not self.available:
            return []
        now = utcnow()
        try:
            unreadable = self._resolve_submissions()[1]
        except Exception as exc:  # pylint: disable=broad-exception-caught
            log.exception('llm lost batch submissions not settled')
            unreadable = f'{type(exc).__name__}: {exc}'
        out = self._unsettled(unreadable, now) if unreadable else []
        for rec in self._open_batches():
            try:
                collected, stop = self._collect_one(rec, now)
            except Exception as exc:  # pylint: disable=broad-exception-caught
                log.exception('llm batch %s collect failed', rec.batch_id)
                self._note_error(rec, f'collect error: {type(exc).__name__}: {exc}')
                continue
            if collected is not None:
                out.append(collected)
            if stop:
                break
        return out

    def _unsettled(self, error: str, now: datetime) -> list[BatchCollect]:
        give_up = timedelta(hours=self._settings.llm_runtime.batch_give_up_hours)
        overdue = {'$gte': now - give_up, '$lt': now - self._creation_window()}
        return [BatchCollect(rec.batch_id, 'unsettled', error=error)
                for rec in find(self._db, LlmBatch, {'purpose': ANNOTATE, 'status': 'submitting',
                                                     'submitted_at': overdue}, sort=[('submitted_at', 1)])]

    def ack(self, batch_id: str) -> bool:
        rec = get(self._db, LlmBatch, batch_id=batch_id)
        if rec is None or rec.status != 'ended':
            return False
        set_fields(self._db, LlmBatch, {'batch_id': batch_id}, status='collected',
                   collected_at=utcnow())
        return True

    def _note_error(self, rec: LlmBatch, error: str) -> None:
        try:
            set_fields(self._db, LlmBatch, {'batch_id': rec.batch_id}, last_error=error[:500])
        except Exception:  # pylint: disable=broad-exception-caught
            log.exception('llm batch %s: could not record error', rec.batch_id)

    def _collect_one(self, rec: LlmBatch, now: datetime) -> tuple[BatchCollect | None, bool]:
        """(result to deliver or None, stop the run) for one open batch."""
        rt = self._settings.llm_runtime
        age_s = (now - rec.submitted_at).total_seconds()
        if rec.status == 'submitting':
            too_long = age_s > rt.batch_give_up_hours * 3600
            return self._give_up(rec, 'its batch was never found', now) if too_long else None, False
        if rec.status == 'in_progress':
            if age_s < rt.batch_poll_minutes * 60:
                return None, False
            try:
                batch = self._sdk.messages.batches.retrieve(rec.batch_id)
            except anthropic.NotFoundError:
                return self._give_up(rec, 'batch not found', now), False
            except anthropic.AnthropicError as exc:
                self._rate_limited(rec.model, exc, now)
                outcome, error = _api_failure(exc)
                if age_s > rt.batch_give_up_hours * 3600:
                    return self._give_up(rec, error, now), False
                self._note_error(rec, error)
                return None, outcome == Outcome.RATE_LIMITED
            if batch.processing_status != 'ended':
                if age_s > rt.batch_give_up_hours * 3600:
                    return self._give_up(rec, f'still {batch.processing_status}', now), False
                return None, False
            rec = LlmBatch.model_validate({**rec.model_dump(), 'status': 'ended',
                                           'ended_at': batch.ended_at or now})
            set_fields(self._db, LlmBatch, {'batch_id': rec.batch_id}, status='ended',
                       ended_at=rec.ended_at)
        try:
            by_id = self._read_results(rec)
        except anthropic.AnthropicError as exc:
            self._rate_limited(rec.model, exc, now)
            outcome, error = _api_failure(exc)
            self._note_error(rec, error)
            log.warning('llm batch %s results: %s', rec.batch_id, error)
            ended_s = (now - (rec.ended_at or rec.submitted_at)).total_seconds()
            if ended_s > rt.batch_results_give_up_hours * 3600:
                return self._give_up(rec, f'results unreadable: {error}', now), False
            return None, outcome == Outcome.RATE_LIMITED
        return self._collect_ended(rec, by_id, now), False

    def _give_up(self, rec: LlmBatch, error: str, now: datetime) -> BatchCollect:
        set_fields(self._db, LlmBatch, {'batch_id': rec.batch_id}, status='failed',
                   last_error=error)
        log.warning('llm batch %s given up: %s', rec.batch_id, error)
        results = tuple(ItemAnnotation(decode_custom_id(cid), Outcome.FAILED,
                                       error=f'batch failed: {error}') for cid in rec.custom_ids)
        return BatchCollect(rec.batch_id, 'failed', results, error)

    def _read_results(self, rec: LlmBatch) -> dict[str, Any]:
        """An ended batch's results keyed by custom_id. Raises the SDK's errors."""
        return {entry.custom_id: entry.result
                for entry in self._sdk.messages.batches.results(rec.batch_id)}

    def _collect_ended(self, rec: LlmBatch, by_id: dict[str, Any], now: datetime) -> BatchCollect:
        """Map an ended batch's results and book its usage once; it stays open until acked.

        Item errors of a capacity or server type are reported RATE_LIMITED so callers do not count
        them as a failed attempt; the other result types (expired, canceled) are FAILED with the type
        as their error. Usage is booked, then marked booked: a crash between the two re-books
        on the next read (an over-count, the safe side for caps); the store has no conditional set to
        make the pair atomic."""
        results: list[ItemAnnotation] = []
        usage = TokenUsage()
        billed = 0
        for custom_id in rec.custom_ids:
            item_id = decode_custom_id(custom_id)
            result = by_id.get(custom_id)
            if result is None:
                results.append(ItemAnnotation(item_id, Outcome.FAILED, error='missing from results'))
            elif result.type == 'succeeded':
                usage += _usage(result.message.usage)
                billed += 1
                results.append(self._annotation(item_id, result.message, now))
            elif result.type == 'errored':
                kind = result.error.error.type
                outcome = Outcome.RATE_LIMITED if kind in _CAPACITY_OR_SERVER_ERROR_TYPES else Outcome.FAILED
                results.append(ItemAnnotation(item_id, outcome, error=f'errored: {kind}'))
            else:
                results.append(ItemAnnotation(item_id, Outcome.FAILED, error=result.type))
        if rec.usage_booked_at is None:
            if billed:
                quota.record(self._db, self._settings, ANNOTATE, rec.model, usage, calls=billed,
                             batch=True, now=now)
            set_fields(self._db, LlmBatch, {'batch_id': rec.batch_id}, usage_booked_at=now)
        return BatchCollect(rec.batch_id, 'ended', tuple(results))

    @staticmethod
    def _annotation(item_id: str, message: Any, now: datetime) -> ItemAnnotation:
        outcome, value, error, _ = _classify(message, AnnotationOut)
        if outcome != Outcome.OK:
            return ItemAnnotation(item_id, outcome, error=error)
        try:
            return ItemAnnotation(item_id, Outcome.OK,
                                  annotation=to_annotation(value, model=message.model, now=now))
        except ValueError as exc:
            return ItemAnnotation(item_id, Outcome.FAILED, error=f'unusable output: {exc}')
