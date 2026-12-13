"""Theme basket weights and price confirmation (spec §2.3 价格确认, §9.2 basket).

Weights: a member's share of the basket's mentions, capped at ``theme.basket_max_weight``.
"""
from __future__ import annotations

import math
from collections.abc import Mapping

from pydantic import TypeAdapter

from intel.contracts import BasketMember, Symbol

_SYMBOL = TypeAdapter(Symbol)


def basket_weights(mention_counts: Mapping[str, float], *, max_weight: float,
                   min_members: int = 1, max_members: int | None = None) -> list[BasketMember]:
    """Mention-share weights, each capped at ``max_weight``; deterministic for equal input.

    Keys are normalized symbols (``$nvda`` and ``NVDA`` are one member); counts that are not
    finite and positive are dropped. The ``max_members`` most-mentioned symbols are kept (ties by
    symbol), fewer than ``min_members`` gives ``[]``. Weight above the cap is handed to the
    uncapped members in proportion to their counts, repeatedly, until none exceeds it.

    With fewer than ``ceil(1 / max_weight)`` members (4 at the default 0.25) every member sits at
    the cap and the weights sum below 1. That is deliberate: no single stock carries more than the
    cap. Code that computes a basket return must divide by the sum of the weights it used
    (``confirm_from_bars`` and ``forward_excess`` do).

    Returns members sorted by weight descending, then symbol.
    """
    merged: dict[str, float] = {}
    for key, count in mention_counts.items():
        count = float(count)
        if math.isfinite(count) and count > 0:
            sym = _SYMBOL.validate_python(key)
            merged[sym] = merged.get(sym, 0.0) + count
    ranked = sorted(merged.items(), key=lambda kv: (-kv[1], kv[0]))
    if max_members is not None:
        ranked = ranked[:max_members]
    if not ranked or len(ranked) < min_members:
        return []

    weights: dict[str, float] = {}
    remaining, mass = ranked, 1.0
    while remaining:
        total = sum(count for _, count in remaining)
        over = [sym for sym, count in remaining if mass * count / total > max_weight]
        if not over:
            for sym, count in remaining:
                weights[sym] = min(max_weight, mass * count / total)
            break
        for sym in over:
            weights[sym] = max_weight
        mass -= max_weight * len(over)
        remaining = [(sym, count) for sym, count in remaining if sym not in over]
    return [BasketMember(symbol=sym, weight=w)
            for sym, w in sorted(weights.items(), key=lambda kv: (-kv[1], kv[0]))]
