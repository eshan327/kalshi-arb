"""Confirm hourly digital prices and settlement-anchored metal forecasts on exchange trades."""

import argparse
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd
from hourly_implied import signal
from metals_pricing import prices
from range_replication import TradeTape

from core.config import API_BASE_URL
from core.markets import get_market_profile
from data.kalshi_rest import _get_json
from research_signals import NORMAL, minute_variances, scheduled_fee, screen

START = pd.Timestamp("2026-10-26", tz="UTC")
END = pd.Timestamp("2026-11-27", tz="UTC")
WEEKS = [pd.Timestamp("2026-10-26", tz="UTC"), pd.Timestamp("2026-11-16", tz="UTC")]


def contracts(root, coin, early=False):
    terms = pd.read_parquet(root / "terms" / f"{coin}.parquet").query("close_ts-open_ts == 900")
    fields = ["ticker", "end_period_ts", "yes_bid", "yes_ask"]
    dirs = [root / "mirror/quote_history", root / "official"] if early else [root / "official"]
    frames = []
    for d in dirs:
        files = [
            p
            for p in sorted(d.glob("*.parquet"))
            if ("2026-09-10" if early else "2026-10-25") <= p.stem < "2026-11-27"
        ]
        frames.append(pd.read_parquet(files, columns=fields, filters=[("coin", "=", coin)]))
    q = (
        pd.concat(frames)
        .drop_duplicates(["ticker", "end_period_ts"], keep="last")
        .set_index(["ticker", "end_period_ts"])
        .sort_index()
    )
    if q.index.has_duplicates or terms.close_ts.duplicated().any():
        raise ValueError(f"Duplicate terms or prices for {coin}")
    return terms, q


def book(q, ticker, t):
    try:
        b, a = q.loc[(ticker, t), ["yes_bid", "yes_ask"]]
    except KeyError:
        return np.nan, np.nan
    return (float(b), float(a)) if 0 <= b < a <= 1 else (np.nan, np.nan)


def validate_market(ticker, coin, hourly=False):
    m = _get_json(f"{API_BASE_URL}/markets/{ticker}")["market"]
    rule = (m["rules_primary"] + " " + m["rules_secondary"]).lower()
    if coin in ("GOLD", "SILVER"):
        series = _get_json(f"{API_BASE_URL}/series/KX{coin}15M")["series"]
        sources = " ".join(x["name"].lower() for x in series["settlement_sources"])
        ok = (
            "pyth" in sources
            and coin.lower() in sources
            and m["strike_type"] == "greater_or_equal"
            and "1-minute" in rule
        )
    else:
        names = {
            "BTC": ("bitcoin", "brti"),
            "ETH": ("ethereum", "erti", "ethusd_rti", "ethusdrti"),
            "SOL": ("solana", "solusd_rti", "solusdrti"),
            "XRP": ("ripple", "xrp"),
        }
        ok = (
            any(n in rule for n in names[coin])
            and "cf benchmarks" in rule
            and any(
                w in rule
                for w in (
                    "sixty seconds",
                    "60 seconds",
                    "60 rti",
                    "sixty-second",
                    "60-second",
                    "one minute",
                    "one-minute",
                )
            )
            and m["strike_type"] == ("greater" if hourly else "greater_or_equal")
        )
    if not ok:
        raise ValueError((ticker, rule[:300]))
    return m


def metals(root, early=False):
    start, end = (
        (pd.Timestamp("2026-09-11", tz="UTC"), pd.Timestamp("2026-10-12", tz="UTC"))
        if early
        else (START, END)
    )
    records = []
    coverage = []
    for coin in ("GOLD", "SILVER"):
        terms, q = contracts(root, coin, early=early)
        f = pd.read_parquet(root / "perps" / f"{coin}.parquet")
        f = f[(f.bid > 0) & (f.ask >= f.bid)]
        mids = dict(zip(f.end_period_ts, (f.bid + f.ask) / 2, strict=True))
        anchors = {
            m.close_ts: (m.settled_ts, math.log(mids[m.close_ts] / m.expiration_value))
            for m in terms.itertuples()
            if m.close_ts in mids and m.expiration_value > 0 and m.settled_ts >= m.close_ts
        }
        selected = terms[
            terms.close_ts.between(int(start.timestamp()), int(end.timestamp()) - 1)
        ].sort_values("close_ts")
        validate_market(selected.iloc[len(selected) // 2].ticker, coin)
        for m in selected.itertuples():
            t = m.close_ts - 300
            b, a = book(q, m.ticker, t)
            known = [
                anchors[c][1]
                for c in range(t // 900 * 900, t - 5400 - 1, -900)
                if c in anchors and anchors[c][0] < t
            ][:4]
            v = (
                minute_variances(mids, t)
                if known and 0 < b < a < 1 and m.floor_strike > 0
                else None
            )
            if not v or v[1] <= 0:
                continue
            strike = m.floor_strike - 0.5 * 10 ** (
                -get_market_profile(coin).settlement_decimals_fallback
            )
            p = NORMAL.cdf((math.log(mids[t] / strike) - known[0]) / math.sqrt(5 * v[1]))
            models = {"latest": p}
            if len(known) == 4:
                models["four"] = prices(mids[t], strike, v[1], known)[0]
                models["latest-common"] = p
            for model, p in models.items():
                y = int(m.result == "yes")
                coverage.append((coin, model, t, y, p, (a + b) / 2))
                order = screen({"ask": a, "bid": b, "market_ticker": m.ticker, "decision_ts": t}, p)
                if order:
                    records.append(
                        (
                            coin,
                            model,
                            t,
                            m.ticker,
                            order["side"],
                            order["limit_price_cents"] / 100,
                            y,
                            *book(q, m.ticker, t + 60),
                            m.ticker,
                        )
                    )
    return records, coverage


def hourly(root):
    records = []
    coverage = []
    for coin in ("BTC", "ETH", "SOL", "XRP"):
        terms, q = contracts(root, coin)
        terms = terms.set_index("close_ts")
        for name in ("selection", "confirmation"):
            checked = False
            files = sorted((root / "verticals" / name).glob(f"*-KX{coin}D.parquet"))
            for file in files:
                data = pd.read_parquet(file)
                for cl, g in data.groupby("close"):
                    if cl not in terms.index:
                        continue
                    x = terms.loc[cl]
                    t = cl - 600
                    z = (
                        g[g.time == t]
                        .set_index("ticker")
                        .sort_values("strike")
                        .rename(columns={"strike": "floor"})
                    )
                    if z.empty or not np.isfinite(x.floor_strike):
                        continue
                    if not checked:
                        validate_market(x.ticker, coin)
                        validate_market(z.index[len(z) // 2], coin, True)
                        checked = True
                    b, a = book(q, x.ticker, t)
                    if not 0 < b < a < 1:
                        continue
                    y = int(x.result == "yes")
                    coverage.append((coin, "interpolate", t, y, np.nan, (a + b) / 2))
                    options = signal(
                        x.floor_strike,
                        b,
                        a,
                        z,
                        (z.bid, z.ask),
                        guard=10 ** (-get_market_profile(coin).settlement_decimals_fallback),
                    )
                    for mode, (_, yes, cap, hedge, hside, hcap) in options.items():
                        records.append(
                            (
                                coin,
                                mode,
                                t,
                                x.ticker,
                                "yes" if yes else "no",
                                cap,
                                y,
                                *book(q, x.ticker, t + 60),
                                x.ticker,
                            )
                        )
                        if hedge:
                            leg = g[(g.time == t + 60) & (g.ticker == hedge)]
                            hb, ha = (
                                (leg.bid.iat[0], leg.ask.iat[0]) if len(leg) else (np.nan, np.nan)
                            )
                            hy = int(z.at[hedge, "result"] == "yes")
                            if int(y == yes) + int(hy == (hside == "yes")) < 1:
                                raise ValueError("Cover settlement mismatch")
                            records.append(
                                (coin, mode, t, hedge, hside, hcap, hy, hb, ha, x.ticker)
                            )
    return records, coverage


def evaluate(root, panel, study):
    root.mkdir(parents=True, exist_ok=True)
    data, cov = (
        metals(panel, early=study == "earlier-metals") if study != "hourly" else hourly(panel)
    )
    cov = pd.DataFrame(cov, columns=["coin", "model", "clock", "outcome", "forecast", "mid"])
    cov.to_csv(root / f"{study}-forecasts.csv", index=False)
    tape = TradeTape(root)
    ledger = []
    for coin, model, t, ticker, side, cap, y, b, a, event in data:
        price = tape.price(ticker, t + 60, side)
        offer = a if side == "yes" else 1 - b
        joint = max(price, offer) if np.isfinite([price, offer]).all() else np.nan
        for check, px in (("print", price), ("quote", offer), ("joint", joint)):
            ok = bool(0 < px < 1 and px <= cap + 1e-8)
            fee = scheduled_fee(px) if ok else 0
            net = float(y == (side == "yes")) - px - fee if ok else 0
            ledger.append(
                {
                    "coin": coin,
                    "model": model,
                    "clock": t,
                    "ticker": ticker,
                    "event": event,
                    "side": side,
                    "cap": cap,
                    "outcome": y,
                    "check": check,
                    "observed": px,
                    "filled": ok,
                    "fee": fee,
                    "net": net,
                    "stress": net - 0.01 * ok,
                }
            )
    frame = pd.DataFrame(ledger)
    frame.to_csv(root / f"{study}-orders.csv", index=False)
    summary = []
    periods = (
        [(x, x + pd.Timedelta(days=7)) for x in WEEKS]
        if study == "hourly"
        else [(START, START + pd.Timedelta(days=16)), (START + pd.Timedelta(days=16), END)]
    )
    if study == "earlier-metals":
        periods = [
            (pd.Timestamp(x, tz="UTC"), pd.Timestamp(y, tz="UTC"))
            for x, y in (("2026-09-11", "2026-10-01"), ("2026-10-01", "2026-10-12"))
        ]
    for start, end in periods:
        for coin in sorted(cov.coin.unique()):
            for model in (
                ("interpolate", "cover")
                if study == "hourly"
                else ("latest", "latest-common", "four")
            ):
                # Cohorts are assigned by expiry day; the midnight decision falls on the previous UTC date.
                offset = 600 if study == "hourly" else 300
                c = cov[
                    (cov.coin == coin)
                    & (cov.model == ("interpolate" if study == "hourly" else model))
                    & ((cov.clock + offset) >= start.timestamp())
                    & ((cov.clock + offset) < end.timestamp())
                ]
                for check in ("quote", "print", "joint"):
                    f = frame[
                        (frame.coin == coin)
                        & (frame.model == model)
                        & (frame.check == check)
                        & ((frame.clock + offset) >= start.timestamp())
                        & ((frame.clock + offset) < end.timestamp())
                    ]
                    days = pd.date_range(start, end, inclusive="left")
                    daily = (
                        f.groupby((f.clock + offset) // 86400)
                        .stress.sum()
                        .reindex(days.asi8 // (10**9 * 86400), fill_value=0)
                        .to_numpy()
                    )
                    idx = np.random.default_rng(610).integers(
                        len(days) - 2, size=(4000, math.ceil(len(days) / 3))
                    )
                    ids = (idx[:, :, None] + np.arange(3)).reshape(4000, -1)[:, : len(days)]
                    summary.append(
                        {
                            "start": str(start.date()),
                            "coin": coin,
                            "model": model,
                            "check": check,
                            "eligible": len(c),
                            "signals": f.event.nunique(),
                            "fills": int(f.filled.sum()),
                            "net": f.net.sum(),
                            "stress": f.stress.sum(),
                            "fees": f.fee.sum(),
                            "ci": np.quantile(daily[ids].mean(1), [0.025, 0.975]).tolist(),
                            "brier": float(((c.forecast - c.outcome) ** 2).mean())
                            if c.forecast.notna().any()
                            else None,
                            "market_brier": float(((c.mid - c.outcome) ** 2).mean())
                            if len(c)
                            else None,
                        }
                    )
    (root / f"{study}.json").write_text(json.dumps(summary, indent=2) + "\n")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("study", choices=["hourly", "metals", "earlier-metals"])
    p.add_argument("--out", type=Path, default=Path("output/cross-market"))
    p.add_argument("--panel", type=Path, default=Path("output/panel"))
    a = p.parse_args()
    evaluate(a.out, a.panel, a.study)
