"""Compare minute-bar execution assumptions with fresh, receipt-time Kalshi depth."""

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd
from panel_data import epoch
from panel_features import HORIZONS, PRIMARY
from requests.exceptions import HTTPError

from core.config import API_BASE_URL
from data.capture import BookReplay, iter_capture
from data.kalshi_rest import _get_json, get_historical_cutoff, get_market_candlesticks

ENDPOINT = "wss://external-api-ws.kalshi.com/trade-api/ws/v2"


def sweep(bids, contracts=1.0, limit=1.0):
    """One-contract buy VWAP against the complementary side of the binary book."""
    left = contracts
    cost = 0.0
    for price, qty in sorted(bids.items(), reverse=True):
        if 1 - price / 100 > limit + 1e-9:
            break
        take = min(left, qty)
        cost += take * (1 - price / 100)
        left -= take
        if left <= 1e-9:
            return cost / contracts
    return np.nan


def sample(path):
    replay = BookReplay()
    observations = []
    tickers = set()
    clock = None
    for row in iter_capture(path, environment="prod", endpoint=ENDPOINT):
        ns = row["received_ns"]
        if clock is None:
            clock = (ns // 60_000_000_000 + 1) * 60
        while clock * 10**9 < ns:
            for ticker, book in replay.books.items():
                if ticker not in replay.updated_ns:
                    continue
                age = (clock * 10**9 - replay.updated_ns[ticker]) / 1e9
                observations.append(
                    {
                        "ticker": ticker,
                        "clock": clock,
                        "age": age,
                        "yes": sweep(book.no),
                        "no": sweep(book.yes),
                    }
                )
            clock += 60
        changed = replay.ingest(row)
        tickers.update(changed)
    return observations, tickers


def audit(root):
    cutoff = epoch(get_historical_cutoff()["market_settled_ts"])
    trials = []
    for asset in PRIMARY:
        path = root / f"forward-{asset}.jsonl"
        obs, tickers = sample(path)
        if not obs:
            continue
        book = pd.DataFrame(obs).set_index(["ticker", "clock"])
        for ticker in sorted(tickers):
            try:
                market = _get_json(f"{API_BASE_URL}/markets/{ticker}")["market"]
            except HTTPError as exc:
                if exc.response.status_code != 404:
                    raise
                market = _get_json(f"{API_BASE_URL}/historical/markets/{ticker}")["market"]
            op, cl = map(epoch, (market["open_time"], market["close_time"]))
            if cl - op != 900:
                continue
            if market.get("result") not in ("yes", "no"):
                continue
            series = ticker.split("-")[0]
            bars = get_market_candlesticks(
                series,
                ticker,
                start_ts=op,
                end_ts=cl,
                archived=bool(
                    market.get("settlement_ts") and epoch(market["settlement_ts"]) < cutoff
                ),
            )
            quote = {}
            for bar in bars:
                b = (bar.get("yes_bid") or {}).get("close_dollars")
                a = (bar.get("yes_ask") or {}).get("close_dollars")
                if b is not None and a is not None and 0 < float(b) < float(a) < 1:
                    quote[bar["end_period_ts"]] = {"yes": float(a), "no": 1 - float(b)}
            for h in HORIZONS:
                decision = cl - h * 60
                arrival = decision + 60
                if (ticker, decision) not in book.index or (ticker, arrival) not in book.index:
                    continue
                if decision not in quote or arrival not in quote:
                    continue
                for side in ("yes", "no"):
                    actual = book.loc[ticker, arrival]
                    original = quote[decision][side]
                    proxy = quote[arrival][side]
                    trials.append(
                        {
                            "ticker": ticker,
                            "h": h,
                            "side": side,
                            "decision": decision,
                            "decision_limit": original,
                            "candle": proxy,
                            "book": actual[side],
                            "age": actual.age,
                            "candle_limit": proxy <= original + 1e-8,
                            "book_limit": actual[side] <= original + 1e-8,
                        }
                    )
    df = pd.DataFrame(trials)
    df.to_csv(root / "depth-observations.csv", index=False)
    results = {}
    for age in (1, 2):
        sub = df[(df.age <= age) & df.book.notna()] if len(df) else df
        delta = (sub.book - sub.candle) * 100 if len(sub) else pd.Series(dtype=float)
        results[f"fresh_{age}s"] = {
            "covered_sides": len(sub),
            "eligible_sides": len(df),
            "tickers": int(sub.ticker.nunique()) if len(sub) else 0,
            "mean_abs_error_cents": float(delta.abs().mean()) if len(sub) else None,
            "max_abs_error_cents": float(delta.abs().max()) if len(sub) else None,
            "candle_limit_pass": int(sub.candle_limit.sum()) if len(sub) else 0,
            "book_limit_pass": int(sub.book_limit.sum()) if len(sub) else 0,
            "disagreements": int((sub.candle_limit != sub.book_limit).sum()) if len(sub) else 0,
        }
    (root / "depth.json").write_text(json.dumps(results, indent=2) + "\n")
    print(json.dumps(results))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    audit(p.parse_args().root)
