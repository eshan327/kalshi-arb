"""Compare a 15-minute market against same-expiry hourly CF thresholds."""

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd
from panel_search import fees
from range_replication import CONFIRM, DEVELOP, TradeTape, quotes
from scipy.special import ndtr, ndtri


def signal(strike, b, a, thresholds, quote, guard=0.01):
    if not 0 < b < a < 1:
        return {}
    levels = thresholds.floor.to_numpy(float)
    lo = np.searchsorted(levels, strike - guard + 1e-9, side="right") - 1
    hi = np.searchsorted(levels, strike + guard - 1e-9, side="left")
    if lo < 0 or hi >= len(levels):
        return {}
    l, u = thresholds.index[[lo, hi]]
    lb, la, ub, ua = (quote[k].get(t, np.nan) for t, k in [(l, 0), (l, 1), (u, 0), (u, 1)])
    if not (0 < lb < la < 1 and 0 < ub < ua < 1):
        return {}
    options = {}
    for yes, base, hedge, hside, hp in ((True, a, u, "no", 1 - ub), (False, 1 - b, l, "yes", la)):
        margin = 1 - base - hp - float(fees(base) + fees(hp))
        if margin >= 0.02 and margin > options.get("cover", (-1,))[0]:
            options["cover"] = (margin, yes, base, hedge, hside, hp)
    if max(a - b, la - lb, ua - ub) > 0.05 + 1e-8 or lb + la < ub + ua:
        return options
    w = (strike - levels[lo]) / (levels[hi] - levels[lo])
    pmin = ndtr((1 - w) * ndtri(lb) + w * ndtri(ub))
    pmax = ndtr((1 - w) * ndtri(la) + w * ndtri(ua))
    for yes, base, p in ((True, a, pmin), (False, 1 - b, 1 - pmax)):
        edge = p - base - float(fees(base))
        if edge >= 0.03 and edge > options.get("interpolate", (-1,))[0]:
            options["interpolate"] = (edge, yes, base, None, None, None)
    return options


def study(root, panel):
    tape = TradeTape(root)
    records = []
    coverage = {}
    binary = pd.read_parquet(
        panel / "features.parquet",
        columns=[
            "ticker",
            "coin",
            "ts",
            "h",
            "y",
            "decision_bid",
            "decision_ask",
            "exec_bid1",
            "exec_ask1",
        ],
        filters=[("h", "=", 10), ("coin", "in", ["BTC", "ETH"])],
    )
    binary = binary[binary.ts % 3600 == 3000].set_index(["coin", "ts"])
    strikes = (
        pd.concat(
            [
                pd.read_parquet(
                    panel / "terms" / f"{coin}.parquet", columns=["ticker", "floor_strike"]
                )
                for coin in ("BTC", "ETH")
            ]
        )
        .set_index("ticker")
        .floor_strike
    )
    for d in DEVELOP + CONFIRM:
        part = "development" if d in DEVELOP else "confirmation"
        for coin in ("BTC", "ETH"):
            f = pd.read_parquet(root / "quotes" / f"{d}-KX{coin}D.parquet")
            for cl, g in f.groupby("close"):
                t = cl - 600
                if (coin, t) not in binary.index:
                    continue
                x = binary.loc[coin, t]
                terms = g.drop_duplicates("ticker").set_index("ticker").sort_values("floor")
                b, a = quotes(g)
                if t not in b.index:
                    continue
                K = strikes[x.ticker]
                if not np.isfinite(K):
                    continue
                coverage[part] = coverage.get(part, 0) + 1
                plans = signal(K, x.decision_bid, x.decision_ask, terms, (b.loc[t], a.loc[t]))
                for mode, (edge, yes, cap, hedge, hside, hcap) in plans.items():
                    orders = [
                        (x.ticker, "yes" if yes else "no", cap, x.y, x.exec_bid1, x.exec_ask1)
                    ]
                    if hedge:
                        hb = b.at[t + 60, hedge] if t + 60 in b.index else np.nan
                        ha = a.at[t + 60, hedge] if t + 60 in a.index else np.nan
                        hy = terms.at[hedge, "result"]
                        if int(x.y if yes else 1 - x.y) + int(hy if hside == "yes" else 1 - hy) < 1:
                            raise ValueError("Hedge payoff violation")
                        orders.append((hedge, hside, hcap, hy, hb, ha))
                    for check in ("bar", "print"):
                        fills = 0
                        net = fee = 0.0
                        filled = []
                        for ticker, side, limit, y, bid, ask in orders:
                            if check == "print":
                                p = tape.price(ticker, t + 60, side)
                            else:
                                p = (
                                    (ask if side == "yes" else 1 - bid)
                                    if 0 <= bid < ask <= 1
                                    else np.nan
                                )
                            if 0 < p < 1 and p <= limit + 1e-7:
                                c = float(fees(p))
                                fee += c
                                fills += 1
                                net += (y if side == "yes" else 1 - y) - p - c
                                filled.append([ticker, side, float(p)])
                        records.append(
                            {
                                "period": part,
                                "check": check,
                                "mode": mode,
                                "coin": coin,
                                "ticker": x.ticker,
                                "clock": t,
                                "margin": edge,
                                "fills": fills,
                                "intended": len(orders),
                                "fees": fee,
                                "net": net,
                                "stress": net - 0.01 * fills,
                                "executions": json.dumps(filled),
                            }
                        )
    cols = [
        "period",
        "check",
        "mode",
        "coin",
        "ticker",
        "clock",
        "margin",
        "fills",
        "intended",
        "fees",
        "net",
        "stress",
        "executions",
    ]
    ledger = pd.DataFrame(records, columns=cols)
    ledger.to_csv(root / "hourly-implied-ledger.csv", index=False)
    summary = {"coincident_expiries": coverage}
    from range_replication import report

    for part, dates in (("development", DEVELOP), ("confirmation", CONFIRM)):
        for mode in ("cover", "interpolate"):
            for check in ("bar", "print"):
                x = ledger[
                    (ledger.period == part) & (ledger["mode"] == mode) & (ledger.check == check)
                ].copy()
                x["unhedged"] = 0
                s = report(x, dates)
                for key in ("range_leg_only", "packages", "partial"):
                    s.pop(key)
                s["complete"] = int((x.fills == x.intended).sum())
                s["partial"] = int(((x.fills > 0) & (x.fills < x.intended)).sum())
                summary[f"{part}-{mode}-{check}"] = s
    (root / "hourly-implied.json").write_text(json.dumps(summary, indent=2) + "\n")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    p.add_argument("--panel", type=Path, default=Path("output/panel"))
    a = p.parse_args()
    study(a.root, a.panel)
