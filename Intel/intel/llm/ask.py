from __future__ import annotations

import logging

from intel.llm.base import LLMClient, Outcome, Purpose, T

log = logging.getLogger(__name__)

PROMPT_CHARS = 60_000


def ask(client: LLMClient, purpose: Purpose, schema: type[T], prompt: str, system: str) -> T | None:
    if len(prompt) > PROMPT_CHARS:
        log.warning('%s: only the first %d of %d characters are read', purpose, PROMPT_CHARS, len(prompt))
        prompt = prompt[:PROMPT_CHARS].rsplit('\n', 1)[0]
    try:
        result = client.generate(purpose, schema, prompt, system=system)
    except Exception:  # pylint: disable=broad-exception-caught
        log.exception('%s: LLM client raised', purpose)
        return None
    if result.outcome is not Outcome.OK:
        log.warning('%s unavailable (%s: %s)', purpose, result.outcome, result.error)
        return None
    return result.value
