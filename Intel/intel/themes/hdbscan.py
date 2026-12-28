from __future__ import annotations

import logging
from collections import defaultdict, deque
from collections.abc import Iterator
from typing import NamedTuple

import numpy as np

log = logging.getLogger(__name__)

_LAMBDA_MAX = 1e12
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
    core = np.empty(len(x))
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

    def __init__(self, n: int, edges: list[tuple[int, int, float]]):
        self.n, self.root = n, 2 * n - 2
        self.children: dict[int, tuple[int, int]] = {}
        self.height: dict[int, float] = {}
        self.size = dict.fromkeys(range(n), 1)
        self._parent = list(range(2 * n - 1))
        for node, (a, b, distance) in enumerate(edges, n):
            left, right = self._top(a), self._top(b)
            self.children[node], self.height[node] = (left, right), distance
            self.size[node] = self.size[left] + self.size[right]
            self._parent[left] = self._parent[right] = node

    def _top(self, node: int) -> int:
        while self._parent[node] != node:
            self._parent[node] = self._parent[self._parent[node]]
            node = self._parent[node]
        return node

    def points(self, node: int) -> Iterator[int]:
        stack = [node]
        while stack:
            node = stack.pop()
            if node < self.n:
                yield node
            else:
                stack.extend(self.children[node])


class _Leaving(NamedTuple):
    cluster: int
    child: int
    density: float
    size: int


def _condensed(tree: _Tree, min_cluster_size: int) -> list[_Leaving]:
    """What leaves each cluster as the density grows: single points, or two clusters where it splits."""
    out: list[_Leaving] = []
    cluster_of, next_cluster, queue = {tree.root: tree.n}, tree.n + 1, deque([tree.root])
    while queue:
        node = queue.popleft()
        cluster, height = cluster_of[node], tree.height[node]
        density = 1.0 / height if height > 1.0 / _LAMBDA_MAX else _LAMBDA_MAX
        big = [side for side in tree.children[node] if tree.size[side] >= min_cluster_size]
        for side in tree.children[node]:
            if side not in big:
                out.extend(_Leaving(cluster, point, density, 1) for point in tree.points(side))
                continue
            cluster_of[side] = cluster
            if len(big) == 2:
                cluster_of[side] = next_cluster
                out.append(_Leaving(cluster, next_cluster, density, tree.size[side]))
                next_cluster += 1
            if side >= tree.n:
                queue.append(side)
    return out


def _stable_clusters(rows: list[_Leaving], root: int) -> set[int]:
    birth, inner = {root: 0.0}, defaultdict(list)
    for row in rows:
        if row.child >= root:
            birth[row.child] = row.density
            inner[row.cluster].append(row.child)
    stability = dict.fromkeys(birth, 0.0)
    for row in rows:
        stability[row.cluster] += (row.density - birth[row.cluster]) * row.size
    kept: set[int] = set()
    for cluster in sorted(birth, reverse=True):
        below = sum(stability[child] for child in inner[cluster])
        if cluster == root or below > stability[cluster]:
            stability[cluster] = below
            continue
        stack = list(inner[cluster])
        while stack:
            child = stack.pop()
            kept.discard(child)
            stack.extend(inner[child])
        kept.add(cluster)
    return kept


def hdbscan_labels(x: np.ndarray, min_cluster_size: int, min_samples: int) -> np.ndarray:
    x = np.asarray(x, dtype=float)
    n = len(x)
    labels = np.full(n, -1, dtype=int)
    finite = np.isfinite(x).all(axis=1) if x.ndim == 2 else np.ones(n, dtype=bool)
    if not finite.all():
        log.warning('hdbscan: %d non-finite rows of %d left out as noise: %s', int((~finite).sum()), n,
                    np.flatnonzero(~finite)[:20].tolist())
        labels[finite] = hdbscan_labels(x[finite], min_cluster_size, min_samples)
        return labels
    if n < max(min_cluster_size, 2):
        return labels
    rows = _condensed(_Tree(n, _mst(_mutual_reachability(x, min_samples))), min_cluster_size)
    kept, up = _stable_clusters(rows, root=n), {row.child: row.cluster for row in rows}
    numbers: dict[int, int] = {}
    for point in range(n):
        cluster = up[point]
        while cluster != n and cluster not in kept:
            cluster = up[cluster]
        if cluster != n:
            labels[point] = numbers.setdefault(cluster, len(numbers))
    return labels
