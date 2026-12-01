"""Price adjacent hourly thresholds using the 15-minute implied level and Perps volatility."""

import argparse
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd
from cross_market_binary import book, contracts
from range_replication import TradeTape
from scipy.special import ndtr, ndtri

from research_signals import minute_variances, scheduled_fee


def reverse_order(k, b, a, legs, variance, tick):
    if not (0 < b < a < 1 and a - b <= 0.05000001 and variance > 0):
        return None
    if len(legs) != 2 or any(
        not (0 < l.bid < l.ask < 1 and l.ask - l.bid <= 0.05000001) for l in legs
    ):
        return None
    out = []
    for l in legs:
        # The range includes both a raw strict comparison and a rounded close.
        shifts = [
            math.log(base / strike) / (math.sqrt(10 * variance) * scale)
            for base in (k - tick / 2, k)
            for strike in (l.floor, l.floor + tick / 2)
            for scale in (0.75, 1.5)
        ]
        bounds = (ndtr(ndtri(b) + min(shifts)), ndtr(ndtri(a) + max(shifts)))
        for yes, cap, p in ((True, l.ask, bounds[0]), (False, 1 - l.bid, 1 - bounds[1])):
            edge = p - cap - scheduled_fee(cap)
            if edge >= 0.05:
                out.append((edge, l.Index, yes, cap, p, (l.ask + l.bid) / 2))
    return min(out, key=lambda it: (-it[0], it[1], not it[2]), default=None)


def run(root, panel, replication):
    tape = TradeTape(root)
    rows = []
    counts = []
    for coin in ("BTC", "ETH"):
        terms, q = contracts(panel, coin)
        terms = terms.set_index("close_ts")
        p = pd.read_parquet(panel / "perps" / f"{coin}.parquet")
        p = p[(p.bid > 0) & (p.ask >= p.bid)]
        mids = dict(zip(p.end_period_ts, (p.bid + p.ask) / 2, strict=True))
        for d in pd.date_range("2026-11-02", "2026-11-26"):
            path = replication / "quotes" / f"{d.date()}-KX{coin}D.parquet"
            if path.exists():
                f = pd.read_parquet(path)
            else:
                f = pd.read_parquet(panel / "verticals/confirmation" / path.name).rename(
                    columns={"strike": "floor", "time": "ts"}
                )
                f["result"] = (f.result == "yes").astype(int)
            for cl, g in f.groupby("close"):
                if cl not in terms.index:
                    continue
                t = cl - 600
                x = terms.loc[cl]
                k = x.floor_strike
                b, a = book(q, x.ticker, t)
                z = g[g.ts == t].set_index("ticker").sort_values("floor")
                lo = z[z.floor <= k - 0.01 + 1e-9].tail(1)
                hi = z[z.floor >= k + 0.01 - 1e-9].head(1)
                estimates = minute_variances(mids, t)
                if not len(lo) or not len(hi) or not estimates:
                    continue
                legs = list(pd.concat([lo, hi]).itertuples())
                counts.append((str(d.date()), coin, cl))
                selected = reverse_order(k, b, a, legs, estimates[1], 0.01)
                if not selected:
                    continue
                edge, ticker, yes, cap, forecast, mid = selected
                side = "yes" if yes else "no"
                result = int(z.at[ticker, "result"])
                later = g[(g.ts == t + 60) & (g.ticker == ticker)]
                arrival = (
                    (later.ask.iat[0] if yes else 1 - later.bid.iat[0])
                    if len(later) and 0 <= later.bid.iat[0] < later.ask.iat[0] <= 1
                    else np.nan
                )
                print_px = tape.price(ticker, t + 60, side)
                joint = max(arrival, print_px) if np.isfinite([arrival, print_px]).all() else np.nan
                for check, px in (("quote", arrival), ("print", print_px), ("joint", joint)):
                    ok = bool(0 < px < 1 and px <= cap + 1e-7)
                    net = float(result == yes) - px - scheduled_fee(px) if ok else 0
                    rows.append(
                        {
                            "date": str(d.date()),
                            "coin": coin,
                            "ticker": ticker,
                            "clock": t,
                            "side": side,
                            "cap": cap,
                            "forecast": forecast,
                            "mid": mid if yes else 1 - mid,
                            "payout": int(result == yes),
                            "edge": edge,
                            "check": check,
                            "filled": ok,
                            "price": px,
                            "net": net,
                            "stress": net - 0.01 * ok,
                        }
                    )
    f = pd.DataFrame(
        rows,
        columns=[
            "date",
            "coin",
            "ticker",
            "clock",
            "side",
            "cap",
            "forecast",
            "mid",
            "payout",
            "edge",
            "check",
            "filled",
            "price",
            "net",
            "stress",
        ],
    )
    f.to_csv(root / "reverse-orders.csv", index=False)
    out = []
    for start, end in (("2026-11-02", "2026-11-08"), ("2026-11-09", "2026-11-26")):
        days = pd.date_range(start, end).strftime("%Y-%m-%d")
        for asset in ("BTC", "ETH", "pooled"):
            for check in ("quote", "print", "joint"):
                g = f[f.date.isin(days) & (f.check == check)]
                if asset != "pooled":
                    g = g[g.coin == asset]
                daily = g.groupby("date").stress.sum().reindex(days, fill_value=0).to_numpy(float)
                n = len(days)
                starts = np.random.default_rng(604).integers(n - 2, size=(4000, math.ceil(n / 3)))
                ix = (starts[:, :, None] + np.arange(3)).reshape(4000, -1)[:, :n]
                out.append(
                    {
                        "start": start,
                        "coin": asset,
                        "check": check,
                        "comparable": sum(
                            start <= d <= end and (c == asset or asset == "pooled")
                            for d, c, _ in counts
                        ),
                        "signals": len(g),
                        "fills": int(g.filled.sum()),
                        "net": float(g.net.sum()),
                        "stress": float(g.stress.sum()),
                        "ci": np.quantile(daily[ix].mean(1), [0.025, 0.975]).tolist(),
                        "brier": float(((g.forecast - g.payout) ** 2).mean()) if len(g) else None,
                        "market_brier": float(((g.mid - g.payout) ** 2).mean()) if len(g) else None,
                    }
                )
    (root / "reverse.json").write_text(json.dumps(out, indent=2) + "\n")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, default=Path("output/cross-market"))
    p.add_argument("--panel", type=Path, default=Path("output/panel"))
    p.add_argument("--replication", type=Path, default=Path("output/replication"))
    a = p.parse_args()
    run(a.out, a.panel, a.replication)
