from __future__ import annotations

from collections.abc import Sequence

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

    def most_alike(self, headlines: Sequence[str], told: Sequence[str], limit: int) -> list[list[int]]:
        """For each headline the places in ``told`` of those nearest in meaning."""
        if not told:
            return [[] for _ in headlines]
        wanted = dict.fromkeys([*headlines, *told])
        if new := [text for text in wanted if text not in self._known]:
            self._known.update(zip(new, self._embedder.embed(new), strict=True))
        self._known = {text: self._known[text] for text in wanted}
        likeness = self._directions(headlines) @ self._directions(told).T
        return np.argsort(-likeness, axis=1, kind='stable')[:, :limit].tolist()
