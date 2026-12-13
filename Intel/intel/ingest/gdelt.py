"""GDELT DOC 2.0 API client (free, no key): news-volume timelines for theme attention and replay.

``build_query`` turns theme keywords into a GDELT query; ``GdeltClient.timeline`` returns per-bucket
article counts (``value``) and GDELT's total monitored articles (``norm``) for a half-open window
``[start, end)`` at day, hour or 15-minute resolution. Everything is naive UTC. No Mongo: responses
are cached on disk, one JSON file per request. Plan: docs/superpowers/plans/2026-12-13-intel-wp1.4.md.
"""
from __future__ import annotations

import re
from collections.abc import Iterable

from intel.config.defaults import GdeltClient as GdeltClientCfg

ENGLISH = 'sourcelang:english'
_NOT_ALLOWED = re.compile(r"[^A-Za-z0-9 .&'\-]")   # quotes, parens, colons and other syntax go
_SPACES = re.compile(r'\s+')


def _clean(keyword: str) -> str:
    words = _SPACES.sub(' ', _NOT_ALLOWED.sub(' ', keyword)).split(' ')
    return ' '.join(w.strip(".-'") for w in words if w.strip(".-'"))


def build_query(keywords: Iterable[str], cfg: GdeltClientCfg, *, english: bool = True) -> str:
    """One GDELT query OR-ing the usable keywords; ``ValueError`` if none is usable.

    Non-ASCII keywords are dropped (they cannot match English sources), single words shorter than
    ``min_keyword_chars`` are dropped (GDELT rejects them), phrases are quoted, duplicates are removed
    case-insensitively, and terms stop at ``max_terms`` or before the query passes ``max_query_chars``.
    GDELT allows one flat OR group in parentheses and no parentheses around a single term.
    """
    suffix = f' {ENGLISH}' if english else ''
    terms: list[str] = []
    seen: set[str] = set()
    for raw in keywords:
        if not raw.isascii():
            continue
        cleaned = _clean(raw)
        if not cleaned or cleaned.lower() in seen:
            continue
        if ' ' not in cleaned and len(cleaned) < cfg.min_keyword_chars:
            continue
        term = f'"{cleaned}"' if ' ' in cleaned else cleaned
        candidate = terms + [term]
        if len(candidate) > cfg.max_terms or len(_join(candidate) + suffix) > cfg.max_query_chars:
            break
        terms = candidate
        seen.add(cleaned.lower())
    if not terms:
        raise ValueError('no usable GDELT keyword')
    return _join(terms) + suffix


def _join(terms: list[str]) -> str:
    return terms[0] if len(terms) == 1 else f'({" OR ".join(terms)})'
