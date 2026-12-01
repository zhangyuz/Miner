"""Pure symbol normalization used by local market-data reads."""

from __future__ import annotations

from ._errors import InvalidArgumentError

_ASCII_WHITESPACE = " \t\r\n\f\v"
_ALLOWED_SOURCE_SYMBOL_CHARACTERS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.^-")
_MAX_SYMBOL_LENGTH = 32


def normalize_symbol(symbol: str) -> str:
    """Return the canonical local market-data spelling for a ticker symbol."""
    if not isinstance(symbol, str):
        raise InvalidArgumentError("symbol must be ASCII text", field="symbol")
    if not symbol.isascii():
        raise InvalidArgumentError("symbol must be ASCII", field="symbol")

    normalized = symbol.strip(_ASCII_WHITESPACE).upper()
    if not normalized or len(normalized) > _MAX_SYMBOL_LENGTH:
        raise InvalidArgumentError("symbol length is invalid", field="symbol")
    if any(character not in _ALLOWED_SOURCE_SYMBOL_CHARACTERS for character in normalized):
        raise InvalidArgumentError("symbol contains unsupported characters", field="symbol")
    return normalized.replace("-", ".")
