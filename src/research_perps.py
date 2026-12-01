"""Historical funding carry and metal basis screens using public minute quotes."""

import argparse
import itertools
import json
import math
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from statistics import mean
from zoneinfo import ZoneInfo

from core.markets import parse_iso8601_to_epoch
from perps_backtest import _missing_funding
from research_signals import load_lines, minute_variances, quote


def volatility_scores(quotes, boundary):
    """QLIKE on the next quarter-hour of returns with a common one-minute variance unit."""
    mids = {ts: mean(pair) for ts, pair in quotes.items()}
    losses = {"train": [], "holdout": []}
    for ts in sorted(mids):
        if ts % 900 or ts < boundary <= ts + 900:
            continue
        estimates = minute_variances(mids, ts)
        future = [mids.get(ts + 60 * i) for i in range(16)]
        if estimates is None or min(estimates) <= 0 or None in future:
            continue
        realized = mean(math.log(b / a) ** 2 for a, b in itertools.pairwise(future))
        scores = [math.log(v) + realized / v for v in estimates]
        losses["train" if ts < boundary else "holdout"].append(scores[1] - scores[0])
    return {
        name: {"windows": len(rows), "ewma_minus_equal_qlike": mean(rows) if rows else None}
        for name, rows in losses.items()
    }


def study(perps, history, boundary, fee_bps):
    manifest = json.loads((perps / "manifest.json").read_text())
    source = json.loads((history / "source.json").read_text())
    ticker = manifest["ticker"]
    if (
        ticker != "KX" + source["asset"] + "PERP"
        or source["environment"] != "prod"
        or manifest["environment"] != "prod"
        or not math.isfinite(fee_bps)
        or fee_bps < 0
    ):
        raise ValueError("Expected matching production exports and a nonnegative fee per side")
    asset_class = manifest["market"]["asset_class"]
    if asset_class not in {"Crypto", "Metals"}:
        raise ValueError("Funding schedule only defined for Crypto and Metals")
    contract_size = float(manifest["market"]["contract_size"])
    quotes = {
        r["end_period_ts"]: pair
        for r in load_lines(perps / "candles.jsonl")
        if (pair := quote(r, False))
    }
    events = {}
    for r in load_lines(perps / "funding_rates.jsonl"):
        ts = parse_iso8601_to_epoch(r["funding_time"])
        if r["market_ticker"] != ticker or ts is None or ts in events:
            raise ValueError("Invalid funding history")
        events[ts] = float(r["funding_rate"]), float(r["mark_price"])
    times = set(events)

    def evaluate(ideas):
        results = {"train": [], "holdout": []}
        skips = Counter()
        for entry, exit_, sign in ideas:
            if entry < boundary <= exit_:
                skips["crossing"] += 1
                continue
            if entry not in quotes or exit_ not in quotes:
                skips["missing_quotes"] += 1
                continue
            if _missing_funding(entry, exit_, asset_class, times):
                skips["incomplete_funding"] += 1
                continue
            start = quotes[entry][int(sign > 0)]
            end = quotes[exit_][int(sign < 0)]
            funding = -sign * sum(
                rate * mark for ts, (rate, mark) in events.items() if entry < ts <= exit_
            )
            gross = 10000 * (sign * (end - start) + funding) / start
            net = gross - fee_bps * (1 + end / start)
            results["train" if exit_ < boundary else "holdout"].append(
                (gross, net, 10000 * funding / start)
            )
        return {
            **{
                key: {
                    "entries": len(v),
                    "mean_bps_before_fees": mean(x[0] for x in v) if v else None,
                    "mean_bps_after_fees": mean(x[1] for x in v) if v else None,
                    "mean_funding_bps": mean(x[2] for x in v) if v else None,
                }
                for key, v in results.items()
            },
            "skipped": dict(skips),
        }

    carry = []
    # Exit at the next scheduled rollover plus one minute, independently of future rates.
    eastern = ZoneInfo("America/New_York")
    for ts, (rate, _) in sorted(events.items()):
        if not rate:
            continue
        local = datetime.fromtimestamp(ts, eastern)
        upcoming = local + timedelta(hours=8 if asset_class == "Crypto" else 24)
        carry.append((ts + 60, upcoming.timestamp() + 60, -1 if rate > 0 else 1))
    result = {
        "ticker": ticker,
        "fee_bps_per_side": fee_bps,
        "funding_events": len(events),
        "carry": evaluate(carry),
        "volatility": volatility_scores(quotes, boundary),
    }
    if asset_class == "Metals":
        basis = []
        for m in source["markets"]:
            close = parse_iso8601_to_epoch(m["close_time"])
            settled = parse_iso8601_to_epoch(m["settlement_ts"])
            if close not in quotes or settled is None or not close <= settled < close + 240:
                continue
            # Compare synchronous close marks, then wait until both the label and
            # the next minute boundary are in the past before pricing the entry.
            reference = float(m["expiration_value"]) * contract_size
            premium = mean(quotes[close]) / reference - 1
            if abs(premium) >= 0.0005:
                entry = 60 * (math.floor(settled / 60) + 1)
                basis.append((entry, entry + 300, -1 if premium > 0 else 1))
        result["metal_basis_5bp"] = evaluate(basis)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--perps", type=Path, required=True)
    parser.add_argument("--history", type=Path, required=True)
    parser.add_argument("--holdout-start", required=True)
    parser.add_argument("--fee-bps", type=float, required=True, help="Assumed taker fee per side")
    args = parser.parse_args()
    boundary = parse_iso8601_to_epoch(args.holdout_start)
    if boundary is None:
        parser.error("Holdout requires an ISO timestamp with UTC offset")
    print(json.dumps(study(args.perps, args.history, boundary, args.fee_bps), indent=2))
