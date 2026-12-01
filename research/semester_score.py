"""Evaluate the fixed confirmation window using paired daily P&L in USD."""

from datetime import date

import numpy as np
from semester_calendar import BLOCK_DAYS, LIQUIDATE, MIN_COVERAGE, confirmation_dates


def assess(candidates, as_of):
    """Rows contain stressed net and comparator P&L and capture counts by UTC date.

    Include closure costs after the final allocation in the final sample day.
    Unknown valuations remain missing. Every registered comparison counts toward
    the one-sided family-wise error budget, including inconclusive comparisons.
    """
    dates = list(confirmation_dates())
    n = len(dates)
    rng = np.random.default_rng(26012026)
    starts = rng.integers(n, size=(16000, (n + BLOCK_DAYS - 1) // BLOCK_DAYS, 1))
    draws = ((starts + np.arange(BLOCK_DAYS)) % n).reshape(len(starts), -1)[:, :n]
    results = {}
    for name, candidate in sorted(candidates.items()):
        days = candidate["days"]
        planned = sum(days.get(d, {}).get("scheduled", 0) for d in dates)
        observed = sum(days.get(d, {}).get("observed", 0) for d in dates)
        coverage = observed / planned if planned else 0.0
        result = {
            "coverage": coverage,
            "observed": observed,
            "scheduled": planned,
            "paired_days": 0,
            "paper_net_usd": None,
            "benchmark_net_usd": None,
            "incremental_usd": None,
            "daily_lower_95_usd": None,
        }
        results[name] = result
        complete = [
            d
            for d in dates
            if d in days
            and all(
                days[d].get(k) is not None and np.isfinite(days[d][k])
                for k in ("net", "benchmark")
            )
        ]
        result["paired_days"] = len(complete)
        if as_of < date.fromisoformat(LIQUIDATE):
            result["status"] = "awaiting confirmation close"
            continue
        if not candidate["verified"]:
            result["status"] = "unverified strategy or model registration"
            continue
        if not candidate["flat"]:
            result["status"] = "awaiting settlement or liquidation"
            continue
        if (
            len(complete) != n
            or coverage < MIN_COVERAGE
            or planned != candidate["expected"]
        ):
            result["status"] = "insufficient coverage or unknown daily equity"
            continue
        values = np.array([[days[d]["net"], days[d]["benchmark"]] for d in dates])
        net, bench = values.sum(axis=0)
        paired = values[:, 0] - values[:, 1]
        lower = float(np.quantile(paired[draws].mean(axis=1), 0.05 / len(candidates)))
        result.update(
            paper_net_usd=float(net),
            benchmark_net_usd=float(bench),
            incremental_usd=float(net - bench),
            daily_lower_95_usd=lower,
        )
        result["status"] = (
            "qualified" if net > 0 and net > bench and lower > 0 else "did not qualify"
        )
    passed = [
        name for name, result in results.items() if result["status"] == "qualified"
    ]
    ranked = sorted(
        passed, key=lambda name: (-results[name]["daily_lower_95_usd"], name)
    )
    winner = None
    if passed and not any(
        r["status"] == "awaiting settlement or liquidation" for r in results.values()
    ):
        winner = ranked[0]
    return {
        "window": [dates[0], dates[-1]],
        "registered_comparisons": len(candidates),
        "winner": winner,
        "qualified": ranked,
        "candidates": results,
    }
