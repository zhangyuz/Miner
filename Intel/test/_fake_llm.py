from __future__ import annotations

from collections.abc import Iterable
from functools import partial
from threading import Lock

from pydantic import ValidationError

from intel.config import PURPOSES
from intel.llm.base import LlmResult, Outcome, Picture, Purpose, T, TokenUsage


class FakeLLM:
    def __init__(self, fixtures: dict | None = None, *, model: str = 'fake-llm',
                 available: bool = True, rate_limit_after: int | None = None,
                 refuse: Iterable[str] = (), truncate: Iterable[str] = (),
                 over_budget: Iterable[str] = (), lost: Iterable[str] = (), lost_first: int = 0, busy_first: int = 0):
        self.generations: dict[str, list[dict]] = dict((fixtures or {}).get('generate', {}))
        self.model = model
        self.rate_limit_after = rate_limit_after
        self.refuse = set(refuse)
        self.truncate = set(truncate)
        self.over_budget = set(over_budget)
        self.lost = set(lost)
        self.lost_first = lost_first
        self.busy_first = busy_first
        self.calls = 0
        self.requests: list[tuple[str, str]] = []
        self.pictures: list[tuple[Picture, ...]] = []
        self._available = available
        self._one_by_one = Lock()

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
        if self.busy_first:
            self.busy_first -= 1
            return Outcome.RATE_LIMITED
        self.calls += 1
        return None

    def outputs(self, purpose: str, prompt: str) -> Iterable[dict]:
        return (entry['output'] for entry in self.generations.get(purpose, []) if entry.get('match', '') in prompt)

    def generate(self, purpose: Purpose, schema: type[T], prompt: str, *,
                 system: str, pictures: tuple[Picture, ...] = ()) -> LlmResult[T]:
        with self._one_by_one:
            blocked = self._gate(purpose)
            if blocked:
                return LlmResult(blocked, error=f'fake: {blocked}')
            self.requests.append((purpose, prompt))
            self.pictures.append(pictures)
            too_early = len(self.requests) <= self.lost_first
        if too_early or any(part in prompt for part in self.lost):
            return LlmResult(Outcome.NO_ANSWER, model=self.model, error='fake: no answer')
        answer = partial(LlmResult, model=self.model, usage=TokenUsage())
        if purpose in self.refuse:
            return answer(Outcome.REFUSED, error='fake refusal')
        if purpose in self.truncate:
            return answer(Outcome.TRUNCATED, error='fake max_tokens')
        for output in self.outputs(purpose, prompt):
            try:
                return answer(Outcome.OK, value=schema.model_validate(output))
            except ValidationError as exc:
                return answer(Outcome.FAILED, error=f'fixture does not fit schema: {exc.error_count()} errors')
        return LlmResult(Outcome.FAILED, model=self.model, error=f'fake: no fixture for {purpose}')
