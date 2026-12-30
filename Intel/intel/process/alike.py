from __future__ import annotations

from collections.abc import Sequence
from itertools import accumulate, chain

import numpy as np

from intel.process.embed import Embedder


class Headlines:
    """Keeps the vectors of the last round: most headlines told by one hour are still there the next."""

    def __init__(self, embedder: Embedder) -> None:
        self._embedder = embedder
        self._known: dict[str, list[float]] = {}

    def _directions(self, texts: Sequence[str]) -> np.ndarray:
        vectors = np.array([self._known[text] for text in texts])
        return vectors / np.linalg.norm(vectors, axis=1, keepdims=True)

    def most_alike(self, events: Sequence[Sequence[str]], told: Sequence[str], limit: int) -> list[list[int]]:
        """For each event the places in ``told`` of those nearest in meaning to any of its reports."""
        if not told:
            return [[] for _ in events]
        reports = list(chain.from_iterable(events))
        wanted = dict.fromkeys([*reports, *told])
        if new := [text for text in wanted if text not in self._known]:
            self._known.update(zip(new, self._embedder.embed(new), strict=True))
        self._known = {text: self._known[text] for text in wanted}
        first_reports = list(accumulate(map(len, events[:-1]), initial=0))
        likeness = np.maximum.reduceat(self._directions(reports) @ self._directions(told).T, first_reports)
        return np.argsort(-likeness, axis=1, kind='stable')[:, :limit].tolist()
