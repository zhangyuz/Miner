"""Deterministic stand-in for the real embedding model: hashed bag of words, L2-normalised.

Texts sharing words get similar vectors, so similarity-based code behaves sensibly in tests,
and nothing is downloaded or loaded.
"""
from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Sequence

_WORD = re.compile(r'\w+', re.UNICODE)


class FakeEmbedder:
    def __init__(self, dim: int = 8, fail: Exception | None = None):
        self.dim = dim
        self.fail = fail
        self.calls: list[list[str]] = []

    def vector(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        for word in _WORD.findall(text.lower()) or ['<empty>']:
            vec[int(hashlib.md5(word.encode()).hexdigest(), 16) % self.dim] += 1.0
        norm = math.sqrt(sum(v * v for v in vec))
        return [v / norm for v in vec]

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.calls.append(list(texts))
        if self.fail is not None:
            raise self.fail
        return [self.vector(t) for t in texts]
