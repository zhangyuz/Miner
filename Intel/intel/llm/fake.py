"""``FakeLLM``: an in-memory ``LLMClient`` that replays fixture JSON, for tests and the offline e2e.

Fixture shape::

    {"annotate": {"<item_id>": <AnnotationOut fields>},
     "generate": {"<purpose>": [{"match": "<substring of the prompt, '' = any>",
                                 "output": <fields of the requested schema>}]}}

Scripted failures: ``rate_limit_after`` (requests after the first N return RATE_LIMITED; set it to
None to lift), ``refuse`` / ``truncate`` (item ids or purposes), ``over_budget`` (purposes),
``available=False``, ``collect_delay`` (collect runs a batch stays open), ``synthesize_missing``
(annotate items without a fixture from their own text instead of failing them).

Recorded for assertions: ``calls`` counts requests that "reached the API"; ``requests`` lists
(purpose, prompt or item id). An invalid annotation fixture fails its item (``ValueError`` also
covers pydantic's ``ValidationError``).
"""
from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from datetime import datetime
from pathlib import Path

from pydantic import ValidationError

from intel.config import PURPOSES
from intel.contracts import Item, utcnow
from intel.llm import prompts
from intel.llm.base import (BatchCollect, BatchSubmit, ItemAnnotation, LlmResult, Outcome, Purpose, T,
                            encode_custom_id)
from intel.llm.schemas import AnnotationOut, to_annotation

ANNOTATE = 'annotate'


class FakeLLM:
    def __init__(self, fixtures: dict | None = None, *, model: str = 'fake-llm',
                 available: bool = True, rate_limit_after: int | None = None,
                 refuse: Iterable[str] = (), truncate: Iterable[str] = (),
                 over_budget: Iterable[str] = (), collect_delay: int = 0,
                 synthesize_missing: bool = False):
        fixtures = fixtures or {}
        self.annotations: dict[str, dict] = dict(fixtures.get('annotate', {}))
        self.generations: dict[str, list[dict]] = dict(fixtures.get('generate', {}))
        self.model = model
        self.rate_limit_after = rate_limit_after
        self.refuse = set(refuse)
        self.truncate = set(truncate)
        self.over_budget = set(over_budget)
        self.collect_delay = collect_delay
        self.synthesize_missing = synthesize_missing
        self.calls = 0
        self.requests: list[tuple[str, str]] = []
        self._available = available
        self._batches: dict[str, dict] = {}
        self._seq = 0

    @classmethod
    def from_file(cls, path: str | Path, **kwargs) -> FakeLLM:
        return cls(json.loads(Path(path).read_text(encoding='utf-8')), **kwargs)

    @property
    def available(self) -> bool:
        return self._available

    def _gate(self, purpose: str) -> Outcome | None:
        if purpose not in PURPOSES:
            raise ValueError(f'unknown LLM purpose {purpose!r}')
        if not self._available:
            return Outcome.UNAVAILABLE
        if purpose in self.over_budget:
            return Outcome.OVER_BUDGET
        if self.rate_limit_after is not None and self.calls >= self.rate_limit_after:
            return Outcome.RATE_LIMITED
        self.calls += 1
        return None

    def generate(self, purpose: Purpose, schema: type[T], prompt: str, *,
                 system: str) -> LlmResult[T]:
        blocked = self._gate(purpose)
        if blocked:
            return LlmResult(blocked, error=f'fake: {blocked}')
        self.requests.append((purpose, prompt))
        if purpose in self.refuse:
            return LlmResult(Outcome.REFUSED, model=self.model, error='fake refusal')
        if purpose in self.truncate:
            return LlmResult(Outcome.TRUNCATED, model=self.model, error='fake max_tokens')
        for entry in self.generations.get(purpose, []):
            if entry.get('match', '') in prompt:
                try:
                    return LlmResult(Outcome.OK, value=schema.model_validate(entry['output']),
                                     model=self.model)
                except ValidationError as exc:
                    return LlmResult(Outcome.FAILED, model=self.model,
                                     error=f'fixture does not fit schema: {exc.error_count()} errors')
        return LlmResult(Outcome.FAILED, model=self.model, error=f'fake: no fixture for {purpose}')

    def summarize(self, purpose: Purpose, schema: type[T], text: str, *,
                  system: str = prompts.SUMMARY_SYSTEM) -> LlmResult[T]:
        return self.generate(purpose, schema, prompts.summarize_user(text), system=system)

    def in_flight(self) -> set[str]:
        return {item.item_id for batch in self._batches.values() for item in batch['items']}

    def in_flight_since(self) -> datetime | None:
        return next((batch['submitted_at'] for batch in self._batches.values()), None)

    def submit_annotations(self, items: Sequence[Item]) -> BatchSubmit:
        """Nothing to send is not a request: it does not count toward ``rate_limit_after``."""
        flying = self.in_flight()
        todo, skipped, failed = [], [], []
        for item in items:
            if item.item_id in flying:
                skipped.append(item.item_id)
            elif encode_custom_id(item.item_id) is None:
                failed.append(ItemAnnotation(item.item_id, Outcome.FAILED,
                                             error='item_id too long for a batch custom_id'))
            elif item.item_id not in {i.item_id for i in todo}:
                todo.append(item)
        if not todo:
            return BatchSubmit(Outcome.OK, in_flight=tuple(skipped), failed=tuple(failed))
        blocked = self._gate(ANNOTATE)
        if blocked:
            return BatchSubmit(blocked, in_flight=tuple(skipped), failed=tuple(failed),
                               error=f'fake: {blocked}')
        self._seq += 1
        batch_id = f'fake_batch_{self._seq}'
        self._batches[batch_id] = {'items': todo, 'polls': 0, 'submitted_at': utcnow()}
        self.requests.extend((ANNOTATE, item.item_id) for item in todo)
        return BatchSubmit(Outcome.OK, batch_id=batch_id,
                           item_ids=tuple(i.item_id for i in todo), in_flight=tuple(skipped),
                           failed=tuple(failed))

    def collect_annotations(self) -> list[BatchCollect]:
        """Like the real client: ended batches come back on every run until acked."""
        if not self._available:
            return []
        out = []
        for batch_id, batch in self._batches.items():
            batch['polls'] += 1
            if batch['polls'] <= self.collect_delay:
                continue
            if batch.get('results') is None:
                batch['results'] = tuple(self._annotate(item) for item in batch['items'])
            out.append(BatchCollect(batch_id, 'ended', batch['results']))
        return out

    def ack(self, batch_id: str) -> bool:
        batch = self._batches.get(batch_id)
        if batch is None or batch.get('results') is None:
            return False
        del self._batches[batch_id]
        return True

    def _annotate(self, item: Item) -> ItemAnnotation:
        if item.item_id in self.refuse:
            return ItemAnnotation(item.item_id, Outcome.REFUSED, error='fake refusal')
        if item.item_id in self.truncate:
            return ItemAnnotation(item.item_id, Outcome.TRUNCATED, error='fake max_tokens')
        raw = self.annotations.get(item.item_id)
        if raw is None and self.synthesize_missing:
            raw = {'lang': item.lang or 'en', 'market_relevant': True, 'event_type': 'other',
                   'stance': 'neutral', 'is_fact': True, 'breaking_candidate': False,
                   'summary_zh': (item.title or item.text)[:80], 'entities': [],
                   'tickers': [{'symbol': t, 'stance': None} for t in item.tickers]}
        if raw is None:
            return ItemAnnotation(item.item_id, Outcome.FAILED, error='fake: no fixture')
        try:
            out = AnnotationOut.model_validate(raw)
            return ItemAnnotation(item.item_id, Outcome.OK,
                                  annotation=to_annotation(out, model=self.model, now=utcnow()))
        except ValueError as exc:
            return ItemAnnotation(item.item_id, Outcome.FAILED, error=f'fake fixture invalid: {exc}')
