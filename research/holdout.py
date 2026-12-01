"""Common one-contract decisions, delayed quotes and day-based inference."""

import csv
import math
import random
from collections import Counter
from pathlib import Path
from statistics import mean

from research_signals import scheduled_fee


def stale_side(pair, previous, spot, prior_spot):
    if not pair or not previous or not spot or not prior_spot:
        return None
    bid, ask = pair
    mid = (bid + ask) / 2
    if not 0.1 <= mid <= 0.9 or ask - bid > 0.030000001:
        return None
    move = 10000 * math.log(spot / prior_spot)
    if abs(move) < 4 or abs(mid - sum(previous) / 2) > 0.010000001:
        return None
    return "yes" if move > 0 else "no"


def offer(pair, side):
    return pair[1] if side == "yes" else 1 - pair[0]


def execute(
    asset,
    ticker,
    day,
    decision,
    side,
    limit,
    entry_quote,
    exit_quote=None,
    settlement=None,
    hold_to_settlement=False,
):
    row = {
        "asset": asset,
        "ticker": ticker,
        "day": day,
        "decision": decision,
        "side": side,
        "limit": limit,
        "status": "no_entry_quote",
        "entry": None,
        "exit": None,
        "fees": 0.0,
        "net": 0.0,
        "stressed": 0.0,
    }
    if entry_quote is None:
        return row
    buy = offer(entry_quote, side)
    if buy > limit + 1e-10 or buy <= 0:
        row["status"] = "outside_limit"
        return row
    if hold_to_settlement:
        sale = float(side == settlement) if settlement in {"yes", "no"} else None
    else:
        sale = (exit_quote[0] if side == "yes" else 1 - exit_quote[1]) if exit_quote else None
    fee = scheduled_fee(buy) + (
        scheduled_fee(sale) if sale is not None and not hold_to_settlement else 0
    )
    net = (sale or 0) - buy - fee
    return {
        **row,
        "status": "priced" if sale is not None else "missing_exit",
        "entry": buy,
        "exit": sale,
        "fees": fee,
        "net": net,
        "stressed": net - 0.01 * (1 + int(not hold_to_settlement)),
    }


def summarize(rows, days):
    # Include recorded zero-signal days. Sample entire days across all assets together.
    daily = {day: [0.0, 0.0] for day in sorted(set(days))}
    for r in rows:
        a = daily[r["day"]]
        a[0] += r["net"]
        a[1] += r["stressed"]
    return dict(
        signals=len(rows),
        outcomes=dict(Counter(r["status"] for r in rows)),
        entries=sum(r["entry"] is not None for r in rows),
        fees=round(sum(r["fees"] for r in rows), 4),
        **daily_summary(daily),
    )


def daily_summary(daily):
    totals = list(daily.values())
    intervals = []
    for i in [0, 1]:
        rng = random.Random(261126)
        vals = [x[i] for x in totals]
        samples = sorted(mean(rng.choices(vals, k=len(vals))) for _ in range(5000)) if vals else []
        intervals.append([round(samples[j], 4) for j in (124, 4874)] if samples else None)
    return {
        "days": len(daily),
        "positive_days": sum(v[0] > 0 for v in totals),
        "net": round(sum(x[0] for x in totals), 4),
        "stress_net": round(sum(x[1] for x in totals), 4),
        "daily_net_interval": intervals[0],
        "daily_stress_interval": intervals[1],
        "by_day": {k: round(v[0], 4) for k, v in daily.items()},
    }


def write_ledger(path: Path, rows):
    if not rows:
        return
    with path.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
