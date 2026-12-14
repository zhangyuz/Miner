"""HDBSCAN in numpy for theme discovery (spec §9.3 step 3; plan WP4.2 Decision 1).

The same definitions as scikit-learn 1.10 ``sklearn.cluster.HDBSCAN`` with its defaults (euclidean,
``cluster_selection_method='eom'``, ``allow_single_cluster=False``, no epsilon), on a dense distance
matrix, so it suits the few thousand points of one discovery round (one n x n float64 matrix,
72 MB at 3000 points):

1. core distance of a point = distance to its ``min_samples``-th nearest neighbour, the point itself
   counted first; mutual reachability = max(core(a), core(b), d(a, b));
2. minimum spanning tree of the mutual reachability graph (Prim), sorted into a single-linkage tree;
3. condensed tree: walking down from the root, a split where both sides have ``min_cluster_size``
   points makes two child clusters at lambda = 1 / distance; a smaller side's points fall out of the
   parent at that lambda;
4. stability of a cluster = sum over its points and child clusters of (lambda out - lambda birth) x size;
5. excess of mass: bottom-up, a cluster is kept if its stability is at least the sum of its kept
   children's, else it is replaced by them; the root is never a cluster;
6. a point gets the label of the kept cluster it fell out of or below; none = noise (-1).

Deviation: a zero distance gives lambda ``_LAMBDA_MAX`` instead of infinity, so stabilities stay finite.
Labels are renumbered 0..k-1 by each cluster's first point (deterministic for equal input).

Node numbering: in the single-linkage tree the leaves are 0..n-1 and merge i makes node n + i; a
condensed tree row is (parent cluster, child cluster or point, lambda, size), with cluster labels >= n.
"""
from __future__ import annotations

import logging
from collections import deque

import numpy as np

log = logging.getLogger(__name__)

_LAMBDA_MAX = 1e12
_ROW_BLOCK = 256           # rows partitioned at a time for core distances


def _mutual_reachability(x: np.ndarray, min_samples: int) -> np.ndarray:
    """One n x n matrix, built in place (memory: 8 n^2 bytes, plus one row block)."""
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
    for start in range(0, len(x), _ROW_BLOCK):
        block = graph[start:start + _ROW_BLOCK]
        core[start:start + len(block)] = np.partition(block, k, axis=1)[:, k]
    np.maximum(graph, core[:, None], out=graph)
    np.maximum(graph, core[None, :], out=graph)
    return graph


def _mst(graph: np.ndarray) -> list[tuple[int, int, float]]:
    """Prim on a dense graph: n - 1 edges (a, b, weight), sorted by weight (stable)."""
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
    """Cluster labels of the rows of ``x`` (-1 = noise; clusters 0..k-1 by first row). Rows with a
    non-finite value are noise (logged); the others are clustered without them."""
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
        for side, is_big in zip(sides, big):
            if is_big and all(big):                       # a true split: a new child cluster
                cluster_of[side] = next_label
                condensed_rows.append((label, next_label, lam, size[side]))
                next_label += 1
            elif is_big:                                  # the cluster carries on as this side
                cluster_of[side] = label
            else:                                         # points fall out of the cluster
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
    for cluster in sorted(stability, reverse=True):       # children carry larger labels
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
