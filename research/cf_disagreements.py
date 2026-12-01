"""Score the existing five-minute CF forecast against matched prediction quotes."""

import argparse
import csv
import json
from collections import defaultdict
from pathlib import Path
from statistics import mean

from holdout import daily_summary

from research_signals import SIGNAL_FIELDS, evaluate, feature_row, load_lines, quote


def matched_rows(observations, history):
    with observations.open() as handle:
        models = [r for r in csv.DictReader(handle) if int(r["nominal_horizon_seconds"]) == 300]
    source = json.loads((history / "source.json").read_text())
    markets = {m["ticker"]: m for m in source["markets"]}
    quotes = {
        (r["market_ticker"], r["candle"]["end_period_ts"]): quote(r["candle"], True)
        for r in load_lines(history / source["candles_file"])
    }
    matched = []
    for obs in models:
        ticker = obs["market_ticker"]
        ts = int(float(obs["eval_ts"]))
        pair = quotes.get((ticker, ts))
        if pair is None:
            continue
        outcome = int(obs["actual_yes"])
        if int(markets[ticker]["result"] == "yes") != outcome:
            raise ValueError("Settlement mismatch")
        p = float(obs["p_model"])
        row = feature_row(ticker, ts, pair, p)
        row.update(
            outcome=outcome,
            future_quote=quotes.get((ticker, ts + 60)),
            previous_quote=quotes.get((ticker, ts - 60)),
            settled=float(obs["outcome_ts"]),
        )
        matched.append(row)
    if len({r["market_ticker"] for r in matched}) != len(matched):
        raise ValueError("Expected one decision per contract")
    return len(models), matched


def compare(observations, history, signals_path=None):
    n, matched = matched_rows(observations, history)
    buckets = defaultdict(list)
    for row in matched:
        p, outcome = row["perp"], row["outcome"]
        gap = abs(p - row["mid"])
        band = "<5c" if gap < 0.05 else "5-10c" if gap < 0.10 else ">=10c"
        buckets[band].append((row["mid"] - outcome) ** 2 - (p - outcome) ** 2)
    # Slope one and zero offsets evaluate the CF probability itself.
    summary, signals = evaluate(matched, {}, 1)
    if signals_path:
        with signals_path.open("w", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=SIGNAL_FIELDS)
            writer.writeheader()
            writer.writerows(signals)
    return {
        "model_rows": n,
        "matched": len(matched),
        "screen": summary,
        "market_minus_model_brier": {
            k: {"n": len(v), "improvement": mean(v)} for k, v in buckets.items()
        },
    }


def panel(comparisons):
    daily = defaultdict(lambda: [0.0, 0.0])
    for comparison in comparisons:
        screen = comparison["screen"]
        for day, net in screen["net_proxy_by_day"].items():
            daily[day][0] += net
            daily[day][1] += net - 0.01 * screen["entries_by_day"].get(day, 0)
    return daily_summary(dict(sorted(daily.items())))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("observations", type=Path)
    parser.add_argument("history", type=Path)
    parser.add_argument("--signals", type=Path, help="Write point-in-time signal CSV")
    parser.add_argument("--also", nargs=2, type=Path, action="append", metavar=("OBS", "HISTORY"))
    args = parser.parse_args()
    result = compare(args.observations, args.history, args.signals)
    if args.also:
        studies = {args.history.name: result}
        for observations, history in args.also:
            studies[history.name] = compare(observations, history)
        result = {"studies": studies, "pooled": panel(studies.values())}
    print(json.dumps(result, indent=2))
