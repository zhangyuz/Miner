from __future__ import annotations

from collections.abc import Iterator

import numpy as np

_CORE_DISTANCE_ROWS_PER_BLOCK = 256


def _mutual_reachability(x: np.ndarray, min_samples: int) -> np.ndarray:
    sq = np.einsum('ij,ij->i', x, x)
    graph = x @ x.T
    graph *= -2.0
    graph += sq[:, None]
    graph += sq[None, :]
    np.maximum(graph, 0.0, out=graph)
    np.sqrt(graph, out=graph)
    np.fill_diagonal(graph, 0.0)
    k = min(min_samples, len(x)) - 1
    core = np.empty(len(x), dtype=x.dtype)
    for start in range(0, len(x), _CORE_DISTANCE_ROWS_PER_BLOCK):
        block = graph[start:start + _CORE_DISTANCE_ROWS_PER_BLOCK]
        core[start:start + len(block)] = np.partition(block, k, axis=1)[:, k]
    np.maximum(graph, core[:, None], out=graph)
    np.maximum(graph, core[None, :], out=graph)
    return graph


def _mst(graph: np.ndarray) -> list[tuple[int, int, float]]:
    n = len(graph)
    in_tree = np.zeros(n, dtype=bool)
    in_tree[0] = True
    best = graph[0].copy()
    source = np.zeros(n, dtype=int)
    edges = []
    for _ in range(n - 1):
        best[in_tree] = np.inf
        j = int(np.argmin(best))
        edges.append((int(source[j]), j, float(best[j])))
        in_tree[j] = True
        closer = graph[j] < best
        best = np.where(closer, graph[j], best)
        source = np.where(closer, j, source)
    edges.sort(key=lambda e: e[2])
    return edges


class _Tree:
    """Single linkage: the leaves are the points 0 to n-1, every merge adds a node, the last one is the root."""

    def __init__(self, x: np.ndarray, edges: list[tuple[int, int, float]]):
        self.n, self.root = len(x), 2 * len(x) - 2
        self.children: dict[int, tuple[int, int]] = {}
        self.size, self._sum = [1] * self.n, list(x)
        self._parent = list(range(2 * self.n - 1))
        for node, (a, b, _) in enumerate(edges, self.n):
            left, right = self.children[node] = self._top(a), self._top(b)
            self.size.append(self.size[left] + self.size[right])
            self._sum.append(self._sum[left] + self._sum[right])
            self._parent[left] = self._parent[right] = node

    def _top(self, node: int) -> int:
        while self._parent[node] != node:
            self._parent[node] = self._parent[self._parent[node]]
            node = self._parent[node]
        return node

    def cohesion(self, node: int) -> float:
        """The mean cosine of the unit vectors of this branch to their centre."""
        return float(np.linalg.norm(self._sum[node])) / self.size[node]

    def likeness_of_sides(self, node: int) -> float:
        left, right = (self._sum[side] for side in self.children[node])
        return float(left @ right / (np.linalg.norm(left) * np.linalg.norm(right)))

    def points(self, node: int) -> Iterator[int]:
        stack = [node]
        while stack:
            node = stack.pop()
            if node < self.n:
                yield node
            else:
                stack.extend(self.children[node])


def _holds_two_topics(tree: _Tree, min_size: int, same_topic: float) -> dict[int, bool]:
    holds = dict.fromkeys(range(tree.n), False)
    for node, (left, right) in tree.children.items():
        holds[node] = holds[left] or holds[right] or (
            min(tree.size[left], tree.size[right]) >= min_size and tree.likeness_of_sides(node) < same_topic)
    return holds


def topics(x: np.ndarray, min_size: int, min_samples: int, min_cohesion: float, same_topic: float) -> list[list[int]]:
    """The rows of the largest branches that are cohesive and hold one topic, however densely all unit vectors are
    connected."""
    if len(x) < min_size:
        return []
    tree = _Tree(x, _mst(_mutual_reachability(x, min_samples)))
    two_topics, found, left = _holds_two_topics(tree, min_size, same_topic), [], [tree.root]
    while left:
        node = left.pop()
        if tree.cohesion(node) >= min_cohesion and not two_topics[node]:
            found.append(sorted(tree.points(node)))
        else:
            left += [side for side in tree.children[node] if tree.size[side] >= min_size]
    return sorted(found)
