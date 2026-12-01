"""Combine executable targets before turnover, or pricing estimates before an order."""

from itertools import combinations

import numpy as np
import pandas as pd


def portfolios(sleeves, close, keep=None):
    # Each day-t target uses data through t-1. Its first daily mark return is
    # observable at the close of t, so lag the risk estimate before weighting.
    returns = close.pct_change(fill_method=None)
    risk = {}
    for name, position in sleeves.items():
        leg = position * returns
        pnl = leg.sum(axis=1).where((returns.notna() | position.eq(0)).all(axis=1))
        risk[name] = 1 / pnl.rolling(60, min_periods=30).std().shift().clip(lower=0.0025)
    risk = pd.DataFrame(risk)
    out = {}
    for count in range(1, len(sleeves) + 1):
        for names in combinations(sleeves, count):
            positions = [sleeves[n] for n in names]
            avg = sum(positions) / count
            for mode in ("equal",) if count == 1 else ("equal", "risk", "agree"):
                key = mode + "_" + "+".join(names)
                if keep is not None and key not in keep:
                    continue
                if mode == "equal":
                    out[key] = avg
                elif mode == "agree":
                    direction = np.sign(avg)
                    votes = sum((np.sign(p) == direction).astype(int) for p in positions)
                    out[key] = avg.where(3 * votes >= 2 * count, 0)
                else:
                    inverse = risk[list(names)]
                    # Keep cash before all selected sleeves have an observable risk history.
                    norm = inverse.sum(axis=1, min_count=count)
                    out[key] = sum(
                        p.mul(inverse[n] / norm, axis=0)
                        for n, p in zip(names, positions, strict=True)
                    ).fillna(0)
    return out


def binary_edges(base):
    estimates = {name: np.array([yes, no]) for name, yes, no in base}
    learned = (estimates["ridge"] + estimates["boost"]) / 2
    calibrated = np.mean(
        [estimates[key] for key in ("flow", "impact", "relative_move", "prior_error")], axis=0
    )
    stack = np.stack([estimates["ridge"], estimates["boost"], calibrated])
    for name, edge in (
        ("learned_mean", learned),
        ("mixed_mean", (learned + calibrated) / 2),
        ("median", np.median(stack, axis=0)),
        ("unanimous", np.min(stack, axis=0)),
    ):
        yield name, *edge
        # Keep both values finite for the order selector, disabling only the rejected side.
        gated = np.where(estimates["fill_value"] > 0, edge, -1e6)
        yield name + "_fill_gate", *gated
