"""Safe exceptions for the market-data domain boundary."""

from __future__ import annotations

_MAX_MESSAGE_LENGTH = 160
_MAX_FIELD_LENGTH = 64
_SAFE_MESSAGE_CHARACTERS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 _-.,:"
)
_SAFE_FIELD_CHARACTERS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-"
)


class MarketDataDomainError(Exception):
    """Base error that exposes only bounded, caller-safe context."""

    __slots__ = ("message", "field")

    def __init__(self, message: str, field: str | None = None) -> None:
        self.message = _safe_message(message)
        self.field = _safe_field(field)
        super().__init__(self.message)


class InvalidArgumentError(MarketDataDomainError):
    """The caller supplied an invalid domain argument."""


class CoverageUnavailableError(MarketDataDomainError):
    """The requested data predates retained coverage."""


class DataNotFoundError(MarketDataDomainError):
    """No local source data exists for the request."""


class ResourceBusyError(MarketDataDomainError):
    """A bounded domain resource is temporarily unavailable."""


class DependencyUnavailableError(MarketDataDomainError):
    """A required local dependency is not ready."""


class DeadlineExceededError(MarketDataDomainError):
    """The request ran past its deadline."""


def _safe_message(value: str) -> str:
    if (
        isinstance(value, str)
        and 0 < len(value) <= _MAX_MESSAGE_LENGTH
        and all(character in _SAFE_MESSAGE_CHARACTERS for character in value)
    ):
        return value
    return "market data domain error"


def _safe_field(value: str | None) -> str | None:
    if value is None:
        return None
    if (
        isinstance(value, str)
        and 0 < len(value) <= _MAX_FIELD_LENGTH
        and all(character in _SAFE_FIELD_CHARACTERS for character in value)
    ):
        return value
    return None


class SourceChangedError(MarketDataDomainError):
    """Stored data behind an earlier page has changed (e.g. re-adjusted after a split)."""
