"""Fetch only the two official strikes bracketing each binary and validate delayed orders."""

import argparse
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd
from cross_market_binary import book
from hourly_implied import signal
from panel_data import epoch, store_frame
from range_replication import TradeTape, valid_terms

from data.kalshi_rest import (
    _public_pages,
    candle_close,
    get_batch_candlesticks,
    get_historical_cutoff,
    get_market_candlesticks,
)
from research_signals import scheduled_fee


def digital_data(panel, coin):
    cols = ["ticker", "end_period_ts", "close_ts", "yes_bid", "yes_ask"]

    def paths(directory):
        return [
            p for p in sorted(directory.glob("*.parquet")) if "2026-08-31" <= p.stem <= "2026-10-25"
        ]

    frames = [
        pd.read_parquet(paths(d), columns=cols, filters=[("coin", "=", coin)])
        for d in (panel / "mirror/quote_history", panel / "official")
    ]
    q = pd.concat(frames).drop_duplicates(["ticker", "end_period_ts"], keep="last")
    return q.set_index(["ticker", "end_period_ts"]).sort_index()


def pair(term, markets, t):
    valid = [
        m
        for m in markets
        if m.get("floor_strike") is not None
        and m.get("strike_type") == "greater"
        and epoch(m["close_time"]) == t
    ]
    below = [m for m in valid if float(m["floor_strike"]) <= term - 0.01 + 1e-9]
    above = [m for m in valid if float(m["floor_strike"]) >= term + 0.01 - 1e-9]
    if not below or not above:
        return []
    return [
        max(below, key=lambda m: float(m["floor_strike"])),
        min(above, key=lambda m: float(m["floor_strike"])),
    ]


def candle(bars, t):
    c = next((b for b in bars if b["end_period_ts"] == t), {})
    return [
        float(v) if (v := candle_close(c, k)) is not None else np.nan
        for k in ("yes_bid", "yes_ask")
    ]


def fetch(root, panel):
    cutoff = epoch(get_historical_cutoff()["market_settled_ts"])
    for coin in ("BTC", "ETH"):
        series = "KX" + coin + "D"
        terms = (
            pd.read_parquet(panel / "terms" / f"{coin}.parquet")
            .query("close_ts-open_ts==900")
            .set_index("close_ts")
        )
        q = digital_data(panel, coin)
        for d in pd.date_range("2026-09-01", "2026-10-25", tz="UTC"):
            folder = "historical-ladders" if int(d.timestamp()) < cutoff else "ladders"
            dest = root / folder / f"{d.date()}-{coin}.parquet"
            if dest.exists():
                continue
            lo = int(d.timestamp())
            hi = lo + 86400
            interval = 4 if d.month == 9 else 1
            available = {}
            if hi > cutoff - 3600:
                ms = _public_pages(
                    "/markets",
                    "markets",
                    {
                        "series_ticker": series,
                        "status": "settled",
                        "min_close_ts": lo - 1,
                        "max_close_ts": hi - 1,
                        "limit": 1000,
                    },
                )
                for m in ms:
                    available.setdefault(epoch(m["close_time"]), []).append(m)
            todo = {}
            jobs = []
            for cl in range(lo, hi, interval * 3600):
                if cl not in terms.index:
                    continue
                x = terms.loc[cl]
                t = cl - 600
                if not np.isfinite(x.floor_strike):
                    continue

                b, a = book(q, x.ticker, t)
                eb, ea = book(q, x.ticker, t + 60)
                row = {
                    "coin": coin,
                    "date": str(d.date()),
                    "clock": t,
                    "ticker": x.ticker,
                    "y": int(x.result == "yes"),
                    "strike": x.floor_strike,
                    "bid": b,
                    "ask": a,
                    "exec_bid": eb,
                    "exec_ask": ea,
                    "low": np.nan,
                    "high": np.nan,
                    "lb": np.nan,
                    "la": np.nan,
                    "ub": np.nan,
                    "ua": np.nan,
                }
                jobs.append(row)
                if not 0 < b < a < 1:
                    continue
                ms = available.get(cl, [])
                if not ms and cl < cutoff:
                    suffix = (
                        pd.Timestamp(cl, unit="s", tz="UTC")
                        .tz_convert("America/New_York")
                        .strftime("%y%b%d%H")
                        .upper()
                    )
                    ms = _public_pages(
                        "/historical/markets",
                        "markets",
                        {"event_ticker": f"{series}-{suffix}", "limit": 1000},
                    )
                matches = pair(x.floor_strike, ms, cl)
                if not matches:
                    continue
                for m, (strike, bid, ask) in zip(
                    matches, (("low", "lb", "la"), ("high", "ub", "ua")), strict=True
                ):
                    if not valid_terms(m, coin):
                        raise ValueError(m["ticker"])
                    row[strike] = m["floor_strike"]
                    if epoch(m["settlement_ts"]) < cutoff:
                        bars = get_market_candlesticks(
                            series, m["ticker"], start_ts=t - 60, end_ts=t, archived=True
                        )
                        row[bid], row[ask] = candle(bars, t)
                    else:
                        todo[m["ticker"]] = (row, bid, ask)
            groups = {}
            for ticker, (row, _, _) in todo.items():
                groups.setdefault(row["clock"] // (4 * 3600), []).append(ticker)
            for subset in groups.values():
                times = [todo[k][0]["clock"] for k in subset]
                bars = get_batch_candlesticks(subset, min(times) - 60, max(times))
                for k in subset:
                    row, bid, ask = todo[k]
                    row[bid], row[ask] = candle(bars[k], row["clock"])
            store_frame(pd.DataFrame(jobs), dest)
            print(d.date(), coin, len(jobs), flush=True)


def analyze(root):
    tape = TradeTape(root)
    paths = {
        p.name: p
        for folder in ("ladders", "historical-ladders")
        for p in (root / folder).glob("*.parquet")
    }
    raw = pd.concat([pd.read_parquet(p) for p in paths.values()], ignore_index=True)
    data = []
    for x in raw.itertuples():
        if not np.isfinite([x.lb, x.la, x.ub, x.ua]).all():
            continue
        bounds = pd.DataFrame({"floor": [x.low, x.high]})
        plans = signal(
            x.strike, x.bid, x.ask, bounds, (pd.Series([x.lb, x.ub]), pd.Series([x.la, x.ua]))
        )
        if "interpolate" not in plans:
            continue
        edge, yes, cap, *_ = plans["interpolate"]
        side = "yes" if yes else "no"
        fee_pred = scheduled_fee(cap)
        print_px = tape.price(x.ticker, x.clock + 60, side)
        quote = (
            (x.exec_ask if yes else 1 - x.exec_bid) if 0 <= x.exec_bid < x.exec_ask <= 1 else np.nan
        )
        for check, px in (
            ("quote", quote),
            ("print", print_px),
            ("joint", max(print_px, quote) if np.isfinite([print_px, quote]).all() else np.nan),
        ):
            filled = bool(0 < px < 1 and px <= cap + 1e-8)
            fee = scheduled_fee(px) if filled else 0
            net = float(x.y == yes) - px - fee if filled else 0
            data.append(
                {
                    "date": x.date,
                    "coin": x.coin,
                    "ticker": x.ticker,
                    "clock": x.clock,
                    "side": side,
                    "check": check,
                    "cap": cap,
                    "conservative_forecast": cap + fee_pred + edge,
                    "midpoint": (x.ask + x.bid) / 2 if yes else 1 - (x.ask + x.bid) / 2,
                    "payout": int(x.y == yes),
                    "price": px,
                    "filled": filled,
                    "net": net,
                    "stress": net - 0.01 * filled,
                }
            )
    ledger = pd.DataFrame(data)
    ledger.to_csv(root / "extended-hourly-orders.csv", index=False)
    result = []
    for month, last in (("09", 30), ("10", 25)):
        calendar = pd.date_range(f"2026-{month}-01", periods=last).strftime("%Y-%m-%d")
        for coin in ("BTC", "ETH", "pooled"):
            g = raw[raw.date.isin(calendar)]
            f = ledger[ledger.date.isin(calendar)]
            if coin != "pooled":
                g = g[g.coin == coin]
                f = f[f.coin == coin]
            for chk, y in f.groupby("check"):
                daily = y.groupby("date").stress.sum().reindex(calendar, fill_value=0)
                rng = np.random.default_rng(318)
                blocks = rng.integers(len(calendar) - 2, size=(5000, math.ceil(len(calendar) / 3)))
                ids = (blocks[:, :, None] + np.arange(3)).reshape(5000, -1)[:, : len(calendar)]
                result.append(
                    {
                        "month": month,
                        "coin": coin,
                        "check": chk,
                        "scheduled": len(calendar)
                        * (6 if month == "09" else 24)
                        * (2 if coin == "pooled" else 1),
                        "listed": len(g),
                        "binary_books": int(((g.bid > 0) & (g.ask < 1) & (g.bid < g.ask)).sum()),
                        "both_brackets": int(g[["lb", "la", "ub", "ua"]].notna().all(axis=1).sum()),
                        "signals": len(y),
                        "fills": int(y.filled.sum()),
                        "net": y.net.sum(),
                        "stress": y.stress.sum(),
                        "days_with_fills": y.loc[y.filled, "date"].nunique(),
                        "best_day": daily.max(),
                        "ex_best_day": daily.sum() - daily.max(),
                        "mean_daily_ci": np.quantile(
                            daily.values[ids].mean(1), [0.025, 0.975]
                        ).tolist(),
                        "brier_conservative": ((y.payout - y.conservative_forecast) ** 2).mean(),
                        "brier_market": ((y.payout - y.midpoint) ** 2).mean(),
                    }
                )
    (root / "extended-hourly.json").write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, default=Path("output/cross-market"))
    p.add_argument("--panel", type=Path, default=Path("output/panel"))
    a = p.parse_args()
    fetch(a.out, a.panel)
    analyze(a.out)
