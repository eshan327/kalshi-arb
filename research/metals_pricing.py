"""Price Pyth-settled metals with the Perps basis known at decision time."""

import argparse
import json
import math
from collections import Counter
from pathlib import Path
from statistics import median

from cf_disagreements import panel

from backtesting.scoring import score_predictions
from core.markets import extract_settlement_decimals, get_market_profile, parse_iso8601_to_epoch
from research_signals import NORMAL, evaluate, feature_row, load_lines, minute_variances, quote


def past_bases(anchors, decision):
    values = []
    for close in range(decision // 900 * 900, decision - 5400 - 1, -900):
        if close in anchors:
            published, value = anchors[close]
            if close <= published < decision:
                values.append(value)
                if len(values) == 4:
                    return values
    return None


def prices(perp, strike, variance, bases):
    center = median(bases)
    dispersion = 1.4826 * median(abs(b - center) for b in bases)
    distance = math.log(perp / strike)
    return (
        NORMAL.cdf((distance - center) / math.sqrt(5 * variance + dispersion**2)),
        NORMAL.cdf((distance - bases[0]) / math.sqrt(5 * variance)),
    )


def study(history, perps, first_close):
    terms = json.loads((history / "source.json").read_text())
    manifest = json.loads((perps / "manifest.json").read_text())
    profile = get_market_profile(terms["asset"])
    if (
        profile.asset not in {"GOLD", "SILVER"}
        or manifest["ticker"] != f"KX{profile.asset}PERP"
        or terms["environment"] != "prod"
        or manifest["environment"] != "prod"
        or manifest["start"] != terms["start_close"]
        or manifest["end"] != terms["end_close"]
    ):
        raise ValueError("Expected matching production metal exports")
    size = float(manifest["market"]["contract_size"])
    mids = {
        r["end_period_ts"]: sum(q) / (2 * size)
        for r in load_lines(perps / "candles.jsonl")
        if (q := quote(r, False))
    }
    quotes = {
        (r["market_ticker"], r["candle"]["end_period_ts"]): quote(r["candle"], True)
        for r in load_lines(history / terms["candles_file"])
    }
    anchors = {}
    for m in terms["markets"]:
        close = parse_iso8601_to_epoch(m["close_time"])
        published = parse_iso8601_to_epoch(m["settlement_ts"])
        index = float(m["expiration_value"]) if m.get("expiration_value") else 0.0
        if close in mids and published is not None and published >= close and index > 0:
            if close in anchors:
                raise ValueError("Conflicting settlement anchor close")
            anchors[close] = published, math.log(mids[close] / index)
    rows, last_anchor, counts = [], [], Counter()
    for m in terms["markets"]:
        close = int(parse_iso8601_to_epoch(m["close_time"]))
        if close < first_close:
            continue
        counts["markets"] += 1
        t, ticker = close - 300, m["ticker"]
        strike = m.get("floor_strike")
        if (
            m.get("strike_type") != "greater_or_equal"
            or not strike
            or float(strike) <= 0
            or close - parse_iso8601_to_epoch(m["open_time"]) != 900
            or m.get("result") not in {"yes", "no"}
        ):
            counts["invalid_terms"] += 1
            continue
        pair = quotes.get((ticker, t))
        variances = minute_variances(mids, t)
        basis = past_bases(anchors, t)
        if not pair or not variances or variances[1] <= 0 or not basis:
            counts["missing_quote_vol_or_published_anchors"] += 1
            continue
        precision = extract_settlement_decimals(m, profile.settlement_decimals_fallback)
        threshold = float(strike) - 0.5 * 10**-precision
        p, p_last = prices(mids[t], threshold, variances[1], basis)
        row = feature_row(ticker, t, pair, p)
        row.update(outcome=int(m["result"] == "yes"), future_quote=quotes.get((ticker, t + 60)))
        rows.append(row)
        last_anchor.append(p_last)
    screen, _ = evaluate(rows, {}, 1)
    y = [r["outcome"] for r in rows]
    forecasts = {
        k: score_predictions(ps, y)
        for k, ps in {
            "midpoint": [r["mid"] for r in rows],
            "four_anchors": [r["perp"] for r in rows],
            "last_anchor": last_anchor,
        }.items()
    }
    return {"coverage": counts, "screen": screen, "forecasts": forecasts}


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("prefix", type=Path)
    p.add_argument("--first-close", required=True)
    args = p.parse_args()
    first = parse_iso8601_to_epoch(args.first_close)
    if first is None:
        p.error("Expected a timezone-aware date for the first holdout close")
    reports = {
        a: study(Path(f"{args.prefix}-{a}"), Path(f"{args.prefix}-KX{a}PERP"), first)
        for a in ("GOLD", "SILVER")
    }
    print(json.dumps({"assets": reports, "pooled": panel(reports.values())}, indent=2))
