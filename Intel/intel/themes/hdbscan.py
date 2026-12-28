from __future__ import annotations

import logging
from collections import deque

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

    parent = list(range(2 * n - 1))

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    children: dict[int, tuple[int, int]] = {}
    height: dict[int, float] = {}
    size = [1] * n + [0] * (n - 1)
    for i, (a, b, w) in enumerate(_mst(_mutual_reachability(x, min_samples))):
        ra, rb, node = find(a), find(b), n + i
        children[node], height[node], size[node] = (ra, rb), w, size[ra] + size[rb]
        parent[ra] = parent[rb] = node
    root = 2 * n - 2

    def points(node: int) -> list[int]:
        stack, out = [node], []
        while stack:
            cur = stack.pop()
            if cur < n:
                out.append(cur)
            else:
                stack.extend(children[cur])
        return out

    condensed_rows: list[tuple[int, int, float, int]] = []
    cluster_of = {root: n}
    next_label = n + 1
    queue = deque([root])
    while queue:
        node = queue.popleft()
        label = cluster_of[node]
        lam = 1.0 / height[node] if height[node] > 1.0 / _LAMBDA_MAX else _LAMBDA_MAX
        sides = children[node]
        big = [size[c] >= min_cluster_size for c in sides]
        true_split = all(big)
        for side, is_big in zip(sides, big):
            if is_big and true_split:
                cluster_of[side] = next_label
                condensed_rows.append((label, next_label, lam, size[side]))
                next_label += 1
            elif is_big:
                cluster_of[side] = label
            else:
                condensed_rows.extend((label, p, lam, 1) for p in points(side))
                continue
            if side >= n:
                queue.append(side)

    birth = {n: 0.0}
    sub_clusters: dict[int, list[int]] = {}
    for par, child, lam, _ in condensed_rows:
        if child >= n:
            birth[child] = lam
            sub_clusters.setdefault(par, []).append(child)
    stability = dict.fromkeys(birth, 0.0)
    for par, _, lam, count in condensed_rows:
        stability[par] += (lam - birth[par]) * count

    selected: dict[int, bool] = {}
    bottom_up = sorted(stability, reverse=True)
    for cluster in bottom_up:
        if cluster == n:
            continue
        below = sum(stability[c] for c in sub_clusters.get(cluster, []))
        if below > stability[cluster]:
            selected[cluster] = False
            stability[cluster] = below
        else:
            selected[cluster] = True
            stack = list(sub_clusters.get(cluster, []))
            while stack:
                cur = stack.pop()
                selected[cur] = False
                stack.extend(sub_clusters.get(cur, []))

    up = {child: par for par, child, _, _ in condensed_rows}
    kept = {c for c, keep in selected.items() if keep}
    raw = np.full(n, -1, dtype=int)
    for p in range(n):
        cur = up[p]
        while cur not in kept and cur != n:
            cur = up[cur]
        if cur in kept:
            raw[p] = cur
    order: dict[int, int] = {}
    for p in range(n):
        if raw[p] != -1:
            labels[p] = order.setdefault(int(raw[p]), len(order))
    return labels
