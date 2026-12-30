"""Per-side trading cost by liquidity tier (Kell validation tiers, spec §6.4)."""

import numpy as np

TIERS = ((50e6, 5e-4), (10e6, 15e-4), (2e6, 30e-4))  # (min average dollar volume, cost per side)
FLOOR_COST = 60e-4


def cost_per_side(dollar_vol):
    """Cost fraction per side for an average daily dollar volume (scalar or array)."""
    cost = np.select([np.asarray(dollar_vol) >= lo for lo, _ in TIERS], [c for _, c in TIERS], FLOOR_COST)
    return float(cost) if np.ndim(cost) == 0 else cost
