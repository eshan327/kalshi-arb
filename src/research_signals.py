"""Fit a small residual model on settled 15-minute contracts and screen taker entries."""

from __future__ import annotations

import argparse
import csv
import itertools
import json
import math
import random
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path
from statistics import NormalDist, mean

from backtesting.scoring import score_predictions
from core.markets import parse_iso8601_to_epoch
from taker_backtest import TAKER_COEFFICIENT

SIGNAL_FIELDS = ("market_ticker", "decision_ts", "side", "contracts", "limit_price_cents")
NORMAL = NormalDist()


def load_lines(path):
    with path.open() as f:
        yield from map(json.loads, f)


def quote(candle, prediction):
    bid_key, ask_key, field = (
        ("yes_bid", "yes_ask", "close_dollars") if prediction else ("bid", "ask", "close")
    )
    try:
        # The historical tier returns fixed-point dollar strings under "close".
        bid_data, ask_data = candle[bid_key], candle[ask_key]
        bid = float(bid_data.get(field, bid_data.get("close")))
        ask = float(ask_data.get(field, ask_data.get("close")))
    except (KeyError, TypeError, ValueError):
        return None
    if not 0 < bid <= ask or not math.isfinite(ask) or (prediction and (ask >= 1 or bid == ask)):
        return None
    return bid, ask


def minute_variances(mids, decision):
    """Equal-weight and EWMA estimates on the same 60 consecutive past returns."""
    prices = [mids.get(decision - i * 60) for i in range(60, -1, -1)]
    if None in prices:
        return None
    squares = [math.log(b / a) ** 2 for a, b in itertools.pairwise(prices)]
    weights = [0.94**i for i in reversed(range(len(squares)))]
    variance = sum(w * s for w, s in zip(weights, squares)) / sum(weights)
    return mean(squares), variance


def perp_forecast(mids, opened, decision, minutes_left):
    """Opening-anchored Perps return, standardized by 60 past one-minute returns."""
    estimates = minute_variances(mids, decision)
    if opened not in mids or estimates is None or estimates[1] <= 0:
        return None
    return NORMAL.cdf(
        math.log(mids[decision] / mids[opened]) / math.sqrt(minutes_left * estimates[1])
    )


def feature_row(ticker, decision, pair, forecast):
    mid = mean(pair)
    dt = datetime.fromtimestamp(decision, UTC)
    return {
        "market_ticker": ticker,
        "decision_ts": decision,
        "day": dt.date().isoformat(),
        "hour_block": dt.hour // 6,
        "band": int(mid * 10),
        "bid": pair[0],
        "ask": pair[1],
        "mid": mid,
        "perp": forecast,
    }


def observations(history, perps):
    source = json.loads((history / "source.json").read_text())
    manifest = json.loads((perps / "manifest.json").read_text())
    if (
        source["environment"] != "prod"
        or manifest["environment"] != "prod"
        or manifest["ticker"] != "KX" + source["asset"] + "PERP"
    ):
        raise ValueError("Prediction and Perps exports must match asset and production environment")
    perp_quotes = {
        r["end_period_ts"]: pair
        for r in load_lines(perps / "candles.jsonl")
        if (pair := quote(r, False))
    }
    mids = {ts: mean(pair) for ts, pair in perp_quotes.items()}
    quotes = {
        (r["market_ticker"], r["candle"]["end_period_ts"]): quote(r["candle"], True)
        for r in load_lines(history / source["candles_file"])
    }
    counts = Counter(markets=len(source["markets"]))
    rows = []
    for m in source["markets"]:
        opened = parse_iso8601_to_epoch(m["open_time"])
        close = parse_iso8601_to_epoch(m["close_time"])
        settled = parse_iso8601_to_epoch(m["settlement_ts"])
        if (
            opened is None
            or close is None
            or settled is None
            or close - opened != 900
            or settled < close
        ):
            counts["invalid_terms"] += 1
            continue
        ts = close - 300
        ticker = m["ticker"]
        pair = quotes.get((ticker, ts))
        if not pair or m["result"] not in {"yes", "no"}:
            counts["missing_decision_quote_or_label"] += 1
            continue
        forecast = perp_forecast(mids, opened, ts, 5)
        if forecast is None:
            counts["missing_perp_window"] += 1
            continue
        row = feature_row(ticker, ts, pair, forecast)
        row.update(
            settled=settled,
            future_quote=quotes.get((ticker, ts + 60)),
            outcome=int(m["result"] == "yes"),
        )
        rows.append(row)
    counts["eligible"] = len(rows)
    return rows, counts


def fit(train):
    """Shrink bucket residuals toward zero and fit one residual slope per asset."""
    if not train:
        raise ValueError("No settled training observations before the boundary")
    buckets = defaultdict(list)
    for r in train:
        buckets[r["band"], r["hour_block"]].append(r["outcome"] - r["mid"])
    offsets = {k: sum(v) / (len(v) + 50) for k, v in buckets.items()}
    xy = xx = 0.0
    for r in train:
        x = r["perp"] - r["mid"]
        xy += x * (r["outcome"] - r["mid"] - offsets[r["band"], r["hour_block"]])
        xx += x * x
    return offsets, min(1.0, max(0.0, xy / (xx + 1)))


def probability(row, offsets, slope):
    adjustment = offsets.get((row["band"], row["hour_block"]), 0)
    return min(1, max(0, row["mid"] + adjustment + slope * (row["perp"] - row["mid"])))


def fee(p):
    # One contract, quadratic coefficient, conservative whole-cent rounding.
    return math.ceil(float(TAKER_COEFFICIENT) * 100 * p * (1 - p) - 1e-12) / 100


def scheduled_fee(price):
    """Default one-contract taker fee in dollars, rounded up to one centicent."""
    return math.ceil(700 * price * (1 - price) - 1e-10) / 10000


def screen(row, p):
    """Decide using current quotes only. One contract per market, 2c excess edge."""
    yes, no = row["ask"], 1 - row["bid"]
    edge_yes = p - yes - fee(yes)
    edge_no = 1 - p - no - fee(no)
    if max(edge_yes, edge_no) < 0.02:
        return None
    side, limit = ("yes", yes) if edge_yes >= edge_no else ("no", no)
    return {
        "market_ticker": row["market_ticker"],
        "decision_ts": row["decision_ts"] + 1,
        "side": side,
        "contracts": 1,
        "limit_price_cents": round(100 * limit, 2),
    }


def evaluate(rows, offsets, slope):
    signals, profits = [], []
    signal_ask_net = delayed_unlimited_net = 0.0
    delayed_quotes = 0
    counts = Counter()
    daily = defaultdict(float)
    entry_days = Counter()
    fee_savings = 0.0
    model, market, outcomes = [], [], []
    groups = defaultdict(list)
    for row in rows:
        p = probability(row, offsets, slope)
        model.append(p)
        market.append(row["mid"])
        outcomes.append(row["outcome"])
        for group in (f"decile_{row['band']}", f"utc_6h_block_{row['hour_block']}"):
            groups[group].append(row["outcome"] - row["mid"])
        daily[row["day"]] += 0
        signal = screen(row, p)
        if signal is None:
            continue
        signals.append(signal)
        yes = signal["side"] == "yes"
        payout = int(row["outcome"] == int(yes))
        indicated = row["ask"] if yes else 1 - row["bid"]
        signal_ask_net += payout - indicated - fee(indicated)
        pair = row["future_quote"]
        if pair is None:
            counts["missing_next_quote"] += 1
            continue
        entry = pair[1] if yes else 1 - pair[0]
        delayed_quotes += 1
        delayed_unlimited_net += payout - entry - fee(entry)
        if entry * 100 > signal["limit_price_cents"] + 1e-8:
            counts["outside_limit"] += 1
            continue
        pnl = payout - entry - fee(entry)
        entry_days[row["day"]] += 1
        fee_savings += fee(entry) - scheduled_fee(entry)
        daily[row["day"]] += pnl
        profits.append(pnl)
    # Resample whole UTC days together to preserve within-day dependence.
    rng = random.Random(327)
    totals = list(daily.values())
    bootstrap = (
        sorted(mean(rng.choices(totals, k=len(totals))) for _ in range(2000))
        if len(totals) > 1
        else []
    )
    return {
        "daily_net_dollars_interval_95": [bootstrap[49], bootstrap[1949]] if bootstrap else None,
        "markets": len(rows),
        "signals": len(signals),
        "priced_entries": len(profits),
        **counts,
        "net_proxy_dollars": round(sum(profits), 4),
        "net_cents_per_entry": round(mean(profits) * 100, 3) if profits else None,
        "execution_diagnostics": {
            "signal_ask_net_all_signals": round(signal_ask_net, 4),
            "next_ask_net_without_limit": round(delayed_unlimited_net, 4),
            "signals_with_next_ask": delayed_quotes,
        },
        "same_entries_schedule_net_dollars": round(sum(profits) + fee_savings, 4),
        "entries_by_day": dict(sorted(entry_days.items())),
        "net_proxy_by_day": {d: round(v, 4) for d, v in sorted(daily.items())},
        "market_brier": score_predictions(market, outcomes)["brier"],
        "model_brier": score_predictions(model, outcomes)["brier"],
        "calibration": {
            k: {"n": len(v), "yes_rate_minus_mid": mean(v)} for k, v in sorted(groups.items())
        },
    }, signals


def apply_frozen(model, history, perps, start, out):
    trained_before = parse_iso8601_to_epoch(model["trained_before"])
    boundary = parse_iso8601_to_epoch(start)
    if trained_before is None or boundary is None or boundary < trained_before:
        raise ValueError("Frozen evaluation must start after training")
    if model["asset"] != json.loads((history / "source.json").read_text())["asset"]:
        raise ValueError("Frozen model asset mismatch")
    rows, counts = observations(history, perps)
    subset = [r for r in rows if r["decision_ts"] >= boundary]
    if not subset:
        raise ValueError("No observations in requested evaluation period")
    offsets = {(b, h): v for b, h, v in model["offsets"]}
    metrics, signals = evaluate(subset, offsets, model["slope"])
    result = {"holdout": metrics, "coverage": counts, "holdout_start": start, "model": model}
    out.mkdir(parents=True, exist_ok=False)
    write_signals(out / "holdout_signals.csv", signals)
    (out / "summary.json").write_text(json.dumps(result, indent=2) + "\n")
    return result


def write_signals(path, signals):
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=SIGNAL_FIELDS)
        writer.writeheader()
        writer.writerows(signals)


def study(history, perps, holdout, out):
    boundary = parse_iso8601_to_epoch(holdout)
    if boundary is None:
        raise ValueError("Holdout requires an ISO timestamp with offset")
    rows, counts = observations(history, perps)
    train = [r for r in rows if r["settled"] < boundary]
    test = [r for r in rows if r["decision_ts"] >= boundary]
    if not test:
        raise ValueError("No holdout observations")
    offsets, slope = fit(train)
    result = {
        "history": str(history),
        "perps": str(perps),
        "holdout_start": holdout,
        "coverage": counts,
        "crossing": len(rows) - len(train) - len(test),
        "slope": slope,
    }
    out.mkdir(parents=True, exist_ok=False)
    model = {
        "asset": json.loads((history / "source.json").read_text())["asset"],
        "trained_before": holdout,
        "slope": slope,
        "offsets": [[band, block, v] for (band, block), v in sorted(offsets.items())],
    }
    (out / "model.json").write_text(json.dumps(model, indent=2) + "\n")
    for name, subset in (("train", train), ("holdout", test)):
        result[name], signals = evaluate(subset, offsets, slope)
        write_signals(out / f"{name}_signals.csv", signals)
    (out / "summary.json").write_text(json.dumps(result, indent=2) + "\n")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("history", "perps", "output-dir"):
        parser.add_argument("--" + flag, type=Path, required=True)
    parser.add_argument("--holdout-start", required=True)
    parser.add_argument(
        "--model", type=Path, help="Score a later period using an existing frozen model"
    )
    args = parser.parse_args()
    inputs = (args.history, args.perps, args.holdout_start, args.output_dir)
    result = (
        apply_frozen(json.loads(args.model.read_text()), *inputs) if args.model else study(*inputs)
    )
    print(json.dumps(result, indent=2))
