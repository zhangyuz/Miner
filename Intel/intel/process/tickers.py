"""Ticker linker (WP2.2): find the US tickers an item mentions and record them on the item.

Mentions come from cashtags (``$TSLA``), bare upper-case symbols when unambiguous (``NVDA``), and
company names: English names from the ``ticker`` collection (legal suffixes stripped), curated aliases
and a seeded Chinese table. Every symbol is validated against the universe. Decisions and their reasons
are in ``docs/superpowers/plans/2026-12-13-intel-wp2.2.md``; curated lists in ``ticker_data``.
"""
from __future__ import annotations

import re

from intel.config.defaults import TickerCfg

_CONNECTORS = frozenset({'and', 'of', '&', 'the', 'for', 'de'})


def _token_key(token: str) -> str:
    return token.lower().rstrip('.,')


def _strip_forms(tokens: list[str], strippable: frozenset[str]) -> list[str]:
    """Every stage of dropping trailing ``strippable`` tokens, longest first; no stage ends in a
    connector word."""
    forms = []
    while tokens:
        if _token_key(tokens[-1]) not in _CONNECTORS:
            forms.append(' '.join(tokens))
        if _token_key(tokens[-1]) not in strippable:
            break
        tokens = tokens[:-1]
    return forms


def name_forms(raw: str | None, cfg: TickerCfg) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Aliases of one company name: (forms with legal suffixes stripped stage by stage, shorter
    forms with trailing descriptors such as ``Technologies`` also stripped). Longest first."""
    if not raw or not any(c.isalpha() for c in raw) or raw.strip().upper() == 'N/A':
        return (), ()
    name = raw
    cut = False
    for sep in (r'\s+-(\s|$)', r','):
        parts = re.split(sep, name, maxsplit=1)
        if len(parts) > 1:
            name, cut = parts[0], True
    tokens = name.split()
    truncated = len(raw) >= cfg.truncated_name_len and not raw[-1].isspace() and not cut
    if truncated and len(tokens) > 1:
        tokens = tokens[:-1]
    tokens = re.sub(r'\([^)]*\)?', ' ', ' '.join(tokens)).split()
    if tokens and tokens[0].lower() == 'the':
        tokens = tokens[1:]
    base = _strip_forms(tokens, frozenset(cfg.legal_suffixes))
    if not base:
        return (), ()
    stripped = frozenset(cfg.descriptors) | _CONNECTORS
    short = _strip_forms(base[-1].split(), stripped)[1:]
    keep = [f for f in base + short if len(f) >= cfg.min_alias_len]
    return tuple(f for f in keep if f in base), tuple(f for f in keep if f not in base)
