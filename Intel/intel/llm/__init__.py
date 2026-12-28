from __future__ import annotations

from pymongo.database import Database

from intel.config import IntelSettings
from intel.llm.base import (BatchCollect, BatchSubmit, ItemAnnotation, LLMClient, LlmResult, Outcome,
                            Purpose, TokenUsage)


def make_client(db: Database, settings: IntelSettings) -> LLMClient:
    if settings.llm.provider == 'claude':
        from intel.llm.claude import ClaudeClient
        return ClaudeClient(db, settings)
    raise ValueError(f'unknown LLM provider {settings.llm.provider!r}')


__all__ = ['BatchCollect', 'BatchSubmit', 'ItemAnnotation', 'LLMClient', 'LlmResult', 'Outcome',
           'Purpose', 'TokenUsage', 'make_client']
