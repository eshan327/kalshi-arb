"""Fit a market-anchored pricing correction and score it on later settled contracts."""

import argparse
import json
import math
from collections import defaultdict
from pathlib import Path

from cf_disagreements import matched_rows, panel
from holdout import daily_summary

from backtesting.scoring import score_predictions
from research_signals import evaluate

FEATURES = ("intercept", "market_confidence", "cf_disagreement", "cf_when_quote_stable")
RIDGE = 25.0


def logit(p):
    p = min(0.99, max(0.01, p))
    return math.log(p / (1 - p))


def features(row):
    market = logit(row["mid"])
    disagreement = max(-1.0, min(1.0, (logit(row["perp"]) - market) / 4))
    stable = abs(row["mid"] - sum(row["previous_quote"]) / 2) <= 0.010000001
    return market, (1.0, max(-1.0, min(1.0, market / 4)), disagreement, disagreement * stable)


def probability(offset, xs, coefficients):
    z = offset + sum(x * b for x, b in zip(xs, coefficients, strict=True))
    return 1 / (1 + math.exp(-z))


def fit(rows):
    if not rows:
        raise ValueError("Empty training set")
    design = [(*features(r), r["outcome"]) for r in rows]
    weights = [0.0] * len(FEATURES)
    # The logistic Hessian is bounded by X'X/4; the trace bounds its largest eigenvalue.
    scale = RIDGE + sum(sum(x * x for x in xs) for _, xs, _ in design) / 4
    for _ in range(3000):
        gradient = [RIDGE * b for b in weights]
        for offset, xs, label in design:
            error = probability(offset, xs, weights) - label
            for j, x in enumerate(xs):
                gradient[j] += error * x
        if max(abs(g) for g in gradient) < 1e-5:
            break
        weights = [b - g / scale for b, g in zip(weights, gradient, strict=True)]
    else:
        raise ArithmeticError("Ridge fit failed to converge")
    return {
        "features": FEATURES,
        "coefficients": weights,
        "ridge": RIDGE,
        "train_rows": len(rows),
        "last_train_settlement": max(r["settled"] for r in rows),
    }


def score(groups, model):
    latest_label = model["last_train_settlement"]
    if tuple(model["features"]) != FEATURES:
        raise ValueError("Unexpected model features")
    periods, all_rows = {}, []
    for name, rows in groups.items():
        if not rows or any(r["decision_ts"] <= latest_label for r in rows):
            raise ValueError("Expected decisions strictly after all training settlements")
        fitted = [{**r, "perp": probability(*features(r), model["coefficients"])} for r in rows]
        periods[name] = {"cf": evaluate(rows, {}, 1)[0], "residual": evaluate(fitted, {}, 1)[0]}
        all_rows.extend(zip(rows, fitted, strict=True))
    if len({r["market_ticker"] for r, _ in all_rows}) != len(all_rows):
        raise ValueError("Repeated market in holdout")
    labels = [r["outcome"] for r, _ in all_rows]
    predictions = {
        "market": [r["mid"] for r, _ in all_rows],
        "cf": [r["perp"] for r, _ in all_rows],
        "residual": [f["perp"] for _, f in all_rows],
    }
    pooled = {
        method: panel([{"screen": s[method]} for s in periods.values()])
        for method in ("cf", "residual")
    }
    difference = defaultdict(lambda: [0.0, 0.0])
    for period in periods.values():
        for sign, method in [(1, "residual"), (-1, "cf")]:
            s = period[method]
            for day, net in s["net_proxy_by_day"].items():
                difference[day][0] += sign * net
                difference[day][1] += sign * (net - 0.01 * s["entries_by_day"].get(day, 0))
    return {
        "periods": periods,
        "pooled": pooled,
        "residual_minus_cf": daily_summary(dict(sorted(difference.items()))),
        "forecasts": {k: score_predictions(p, labels) for k, p in predictions.items()},
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("fit", "score"))
    parser.add_argument("model", type=Path)
    parser.add_argument(
        "--pair",
        nargs=2,
        type=Path,
        required=True,
        action="append",
        metavar=("OBSERVATIONS", "HISTORY"),
    )
    args = parser.parse_args()
    groups = {
        hist.name: [r for r in matched_rows(obs, hist)[1] if r["previous_quote"]]
        for obs, hist in args.pair
    }
    if args.action == "fit":
        rows = [r for group in groups.values() for r in group]
        if len({r["market_ticker"] for r in rows}) != len(rows):
            raise ValueError("Duplicate training market")
        model = {**fit(rows), "training_sources": sorted(groups)}
        with args.model.open("x") as out:
            out.write(json.dumps(model, indent=2) + "\n")
    else:
        print(json.dumps(score(groups, json.loads(args.model.read_text())), indent=2))
