from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from itertools import accumulate, chain

import numpy as np

from intel.process.embed import Embedder

SAME_SUBJECT = 0.66


@dataclass(frozen=True)
class Alike:
    groups: list[list[int]]
    told: list[list[int]]


def _grouped(likeness: np.ndarray) -> list[list[int]]:
    left, groups = list(range(len(likeness))), []
    while left:
        first = left.pop(0)
        nearest_first = np.argsort(-likeness[first], kind='stable').tolist()
        near = [n for n in nearest_first if n in left and likeness[first, n] >= SAME_SUBJECT]
        left = [n for n in left if n not in near]
        groups.append([first, *near])
    return groups


class Headlines:
    """Keeps the vectors of the last round: most headlines told by one hour are still there the next."""

    def __init__(self, embedder: Embedder) -> None:
        self._embedder = embedder
        self._known: dict[str, np.ndarray] = {}

    def _directions(self, texts: Sequence[str]) -> np.ndarray:
        vectors = np.array([self._known[text] for text in texts])
        return vectors / np.linalg.norm(vectors, axis=1, keepdims=True)

    def compare(self, events: Sequence[Sequence[str]], told: Sequence[str]) -> Alike:
        """An event is as near to another or to a told line as the nearest of its reports. The nearest lines come
        first."""
        reports = list(chain.from_iterable(events))
        wanted = dict.fromkeys([*reports, *told])
        if new := [text for text in wanted if text not in self._known]:
            self._known.update(zip(new, np.array(self._embedder.embed(new), dtype=np.float32), strict=True))
        self._known = {text: self._known[text] for text in wanted}
        first_reports = list(accumulate(map(len, events[:-1]), initial=0))
        directions = self._directions(reports)
        to_reports = np.maximum.reduceat(directions @ directions.T, first_reports)
        to_told = (np.maximum.reduceat(directions @ self._directions(told).T, first_reports) if told
                   else np.empty((len(events), 0)))
        return Alike(_grouped(np.maximum.reduceat(to_reports, first_reports, axis=1)),
                     np.argsort(-to_told, axis=1, kind='stable').tolist())
