from __future__ import annotations

import re
from collections.abc import Iterable

SAME_NEWS_OVERLAP = 0.25
_BETWEEN_PARTS = re.compile(r'[，。；：！？、]|[,.;:!?](?=\s|$)')


def _words(text: str) -> set[str]:
    plain = re.sub(r'https?://\S+', ' ', text.lower())
    return {*re.findall(r'[a-z0-9]+', plain), *re.findall(r'(?=([\u4e00-\u9fff]{2}))', plain)}


def repeats(text: str, said: Iterable[str], overlap: float = SAME_NEWS_OVERLAP) -> bool:
    words = _words(text)
    return any(words & other and len(words & other) >= overlap * min(len(words), len(other))
               for other in map(_words, said))


def _parts(text: str) -> set[str]:
    return {re.sub(r'\s', '', part) for part in _BETWEEN_PARTS.split(text.lower())} - {''}


def says_nothing_new(text: str, said: Iterable[str]) -> bool:
    """Only what was said word for word: an opposite differs in a single word."""
    return any(_parts(text) <= _parts(other) for other in said)
