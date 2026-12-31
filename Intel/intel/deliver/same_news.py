from __future__ import annotations

import re
from collections.abc import Iterable

SAME_NEWS_OVERLAP = 0.25
NOTHING_NEW_OVERLAP = 0.8


def _words(text: str) -> set[str]:
    plain = re.sub(r'https?://\S+', ' ', text.lower())
    return {*re.findall(r'[a-z0-9]+', plain), *re.findall(r'(?=([\u4e00-\u9fff]{2}))', plain)}


def repeats(text: str, said: Iterable[str], overlap: float = SAME_NEWS_OVERLAP) -> bool:
    words = _words(text)
    return any(words & other and len(words & other) >= overlap * min(len(words), len(other))
               for other in map(_words, said))


def _numbers(text: str) -> set[str]:
    return {*re.findall(r'\d+(?:[.,]\d+)*', text)}


def says_nothing_new(text: str, said: Iterable[str]) -> bool:
    words, numbers = _words(text), _numbers(text)
    return any(len(words & _words(other)) >= NOTHING_NEW_OVERLAP * len(words) and numbers <= _numbers(other)
               for other in said)
