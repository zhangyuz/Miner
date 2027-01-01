from __future__ import annotations

import logging

from celery.exceptions import SoftTimeLimitExceeded

from intel.llm.base import LLMClient, LlmResult, Outcome, Purpose, T

log = logging.getLogger(__name__)

PROMPT_CHARS = 150_000


def ask(client: LLMClient, purpose: Purpose, schema: type[T], prompt: str, system: str) -> LlmResult[T]:
    if len(prompt) > PROMPT_CHARS:
        log.warning('%s: only the first %d of %d characters are read', purpose, PROMPT_CHARS, len(prompt))
        prompt = prompt[:PROMPT_CHARS].rsplit('\n', 1)[0]
    try:
        result = client.generate(purpose, schema, prompt, system=system)
    except SoftTimeLimitExceeded:
        raise
    except Exception as error:  # pylint: disable=broad-exception-caught
        log.exception('%s: LLM client raised', purpose)
        return LlmResult(Outcome.FAILED, error=repr(error))
    if not result.ok:
        log.warning('%s has no answer: %s', purpose, result.problem)
    return result
