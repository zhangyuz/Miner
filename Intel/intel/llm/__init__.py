"""LLM layer: provider-neutral protocol, Claude adapter, quota ledger, scripted fake.

Stages depend on ``LLMClient`` only and get one from ``make_client``; tests pass a ``FakeLLM``.
"""
from __future__ import annotations

from pymongo.database import Database

from intel.config import IntelSettings
from intel.llm.base import (BatchCollect, BatchSubmit, ItemAnnotation, LLMClient, LlmResult, Outcome,
                            Purpose, TokenUsage)


def make_client(db: Database, settings: IntelSettings) -> LLMClient:
    """The configured provider's client (``settings.llm.provider``)."""
    if settings.llm.provider == 'claude':
        from intel.llm.claude import ClaudeClient
        return ClaudeClient(db, settings)
    raise ValueError(f'unknown LLM provider {settings.llm.provider!r}')


__all__ = ['BatchCollect', 'BatchSubmit', 'ItemAnnotation', 'LLMClient', 'LlmResult', 'Outcome',
           'Purpose', 'TokenUsage', 'make_client']
