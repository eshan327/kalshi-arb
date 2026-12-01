"""Synchronous block uncertainty for the preselected secondary comparisons."""

import numpy as np
import pandas as pd


def simultaneous(series, block):
    daily = pd.DataFrame(series).fillna(0.0)
    n = len(daily)
    if n < 2 * block or daily.empty:
        return {}
    vals = daily.to_numpy()
    rng = np.random.default_rng(27061)
    starts = rng.integers(n, size=(4000, (n + block - 1) // block, 1))
    idx = ((starts + np.arange(block)) % n).reshape(4000, -1)[:, :n]
    # Reuse each draw across strategies. The maximum accounts for their shared trades.
    draws = np.column_stack([vals[:, i][idx].mean(1) for i in range(vals.shape[1])])
    mean = vals.mean(0)
    sd = draws.std(axis=0, ddof=1)
    valid = sd > 1e-12
    multiplier = (
        np.quantile(((draws[:, valid] - mean[valid]) / sd[valid]).max(axis=1), 0.95)
        if valid.any()
        else 0.0
    )
    return dict(zip(daily.columns, np.round(mean - multiplier * sd, 8), strict=True))
