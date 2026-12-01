"""Evaluate complementary threshold contracts including the unpaired-leg loss."""

import argparse
import json
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
from panel_data import days, epoch, stamp, store_frame

from core.config import API_BASE_URL, KALSHI_ENV
from data.kalshi_rest import (
    _get_json,
    _public_pages,
    get_batch_candlesticks,
    get_historical_cutoff,
    get_market_candlesticks,
)
from research_signals import scheduled_fee

SERIES = ("KXBTCD", "KXETHD", "KXSOLD", "KXXRPD")
PERIODS = (("selection", date(2026, 10, 26)), ("confirmation", date(2026, 11, 16)))


def collect(root):
    if KALSHI_ENV != "prod":
        raise ValueError("Use production data")
    cutoff = epoch(get_historical_cutoff()["market_settled_ts"])
    archive = {}
    for series in SERIES:
        terms = _get_json(f"{API_BASE_URL}/series/{series}")["series"]
        if terms["fee_type"] != "quadratic" or float(terms["fee_multiplier"]) != 1:
            raise ValueError(f"Unexpected ladder fees for {series}")
    for name, first in PERIODS:
        for d in days(first, first + timedelta(days=6)):
            for series in SERIES:
                path = root / name / f"{d}-{series}.parquet"
                if path.exists():
                    continue
                lo = stamp(d)
                rows = _public_pages(
                    "/markets",
                    "markets",
                    {
                        "series_ticker": series,
                        "status": "settled",
                        "min_close_ts": lo - 1,
                        "max_close_ts": lo + 86400 - 1,
                    },
                )
                if lo < cutoff:
                    if series not in archive:
                        archive[series] = _public_pages(
                            "/historical/markets", "markets", {"series_ticker": series}
                        )
                    rows.extend(
                        m for m in archive[series] if lo <= epoch(m["close_time"]) < lo + 86400
                    )
                archived = {
                    m["ticker"]
                    for m in rows
                    if m.get("settlement_ts") and epoch(m["settlement_ts"]) < cutoff
                }
                terms = defaultdict(dict)
                for m in rows:
                    close = epoch(m["close_time"])
                    if (
                        not lo <= close < lo + 86400
                        or close % 3600
                        or m.get("strike_type") != "greater"
                        or m["result"] not in ("yes", "no")
                    ):
                        continue
                    if m.get("floor_strike") is None or not m.get("event_ticker"):
                        continue
                    terms[m["event_ticker"], close][m["ticker"]] = (
                        float(m["floor_strike"]),
                        m["result"],
                    )
                data = []
                for (event, close), markets in terms.items():
                    if len(markets) < 2:
                        continue
                    tickers = list(markets)
                    for start in range(0, len(tickers), 80):
                        chunk = tickers[start : start + 80]
                        recent = [ticker for ticker in chunk if ticker not in archived]
                        bars = (
                            get_batch_candlesticks(recent, close - 21 * 60, close - 3 * 60)
                            if recent
                            else {}
                        )
                        for ticker in chunk:
                            if ticker in archived:
                                bars[ticker] = get_market_candlesticks(
                                    series,
                                    ticker,
                                    start_ts=close - 21 * 60,
                                    end_ts=close - 3 * 60,
                                    archived=True,
                                )
                        for ticker, values in bars.items():
                            for c in values:
                                t = c["end_period_ts"]
                                if not close - 20 * 60 <= t <= close - 3 * 60:
                                    continue

                                def price(side, c=c):
                                    item = c.get(side) or {}
                                    return item.get("close_dollars", item.get("close"))

                                k, y = markets[ticker]
                                data.append(
                                    (
                                        series,
                                        event,
                                        ticker,
                                        close,
                                        k,
                                        y,
                                        t,
                                        price("yes_bid"),
                                        price("yes_ask"),
                                    )
                                )
                f = pd.DataFrame(
                    data,
                    columns=[
                        "series",
                        "event",
                        "ticker",
                        "close",
                        "strike",
                        "result",
                        "time",
                        "bid",
                        "ask",
                    ],
                )
                for col in ["bid", "ask"]:
                    f[col] = pd.to_numeric(f[col], errors="coerce")
                store_frame(f, path)
                print(name, d, series, len(terms), len(f), flush=True)


def scan(frame):
    counters = Counter()
    ledger = []
    for (event, close), g in frame.groupby(["event", "close"]):
        counters["events"] += 1
        terms = g.drop_duplicates("ticker").sort_values("strike")
        if (
            terms.strike.duplicated().any()
            or (np.diff((terms.result == "yes").astype(int)) > 0).any()
        ):
            counters["inconsistent_settlement_or_strikes"] += 1
            continue
        # Keep zero bids/one asks for exit loss, while requiring both asks to be positive.
        bid = g.pivot(index="time", columns="ticker", values="bid").reindex(columns=terms.ticker)
        ask = g.pivot(index="time", columns="ticker", values="ask").reindex_like(bid)
        valid = (bid >= 0) & (ask <= 1) & (bid < ask)
        ask = ask.where(valid)
        bid = bid.where(valid)
        times = range(close - 1200, close - 299, 60)
        for t in times:
            if t not in bid.index:
                continue
            a = ask.loc[t].to_numpy()
            b = bid.loc[t].to_numpy()
            cost_a = a + np.ceil(700 * a * (1 - a) - 1e-10) / 10000
            no = 1 - b
            cost_b = no + np.ceil(700 * no * (1 - no) - 1e-10) / 10000
            # A running minimum lower-strike cost covers every possible vertical in linear time.
            best = None
            low = None
            for high in range(len(terms)):
                if low is not None and np.isfinite(cost_b[high]):
                    margin = 1 - cost_a[low] - cost_b[high]
                    if best is None or margin > best[0]:
                        best = (margin, low, high)
                if np.isfinite(cost_a[high]) and (low is None or cost_a[high] < cost_a[low]):
                    low = high
            if best is None:
                continue
            counters["comparable_event_minutes"] += 1
            if best[0] < 0.01 - 1e-10:
                continue
            margin, low, high = best
            contracts = [(low, True, a[low]), (high, False, no[high])]
            fills = []
            for idx, yes, limit in contracts:
                if t + 60 not in bid.index:
                    continue
                p = ask.loc[t + 60].iat[idx] if yes else 1 - bid.loc[t + 60].iat[idx]
                if np.isfinite(p) and 0 < p <= limit + 1e-9:
                    fills.append((idx, yes, p))
            net = 0.0
            missing_exit = False
            for idx, yes, p in fills:
                if len(fills) == 2:
                    sale = float((terms.result.iat[idx] == "yes") == yes)
                    fee_exit = 0.0
                else:
                    sale = (
                        np.nan
                        if t + 120 not in bid.index
                        else (bid.loc[t + 120].iat[idx] if yes else 1 - ask.loc[t + 120].iat[idx])
                    )
                    missing_exit = not np.isfinite(sale)
                    sale = 0 if missing_exit else sale
                    fee_exit = scheduled_fee(sale)
                net += sale - p - scheduled_fee(p) - fee_exit
            counters[f"filled_{len(fills)}"] += 1
            ledger.append(
                {
                    "event": event,
                    "decision": t,
                    "margin": margin,
                    "low": terms.ticker.iat[low],
                    "high": terms.ticker.iat[high],
                    "legs": len(fills),
                    "missing_exit": missing_exit,
                    "net": net,
                }
            )
            break
    return counters, ledger


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=["fetch", "score"])
    p.add_argument("root", type=Path)
    args = p.parse_args()
    if args.action == "fetch":
        collect(args.root)
    else:
        output = {}
        for name, first in PERIODS:
            counts = Counter()
            ledger = []
            for d in days(first, first + timedelta(days=6)):
                for series in SERIES:
                    c, l = scan(pd.read_parquet(args.root / name / f"{d}-{series}.parquet"))
                    counts.update(c)
                    ledger.extend(l)
            pd.DataFrame(
                ledger,
                columns=[
                    "event",
                    "decision",
                    "margin",
                    "low",
                    "high",
                    "legs",
                    "missing_exit",
                    "net",
                ],
            ).to_csv(args.root / f"{name}-ledger.csv", index=False)
            output[name] = {**counts, "signals": len(ledger), "net": sum(r["net"] for r in ledger)}
        print(json.dumps(output, indent=2))
