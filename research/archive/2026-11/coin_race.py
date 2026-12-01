"""Five-way 15-minute relative-return pricing from component markets and Perps."""

import argparse
import itertools
import json
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
from panel_data import days, epoch, stamp, store_frame
from panel_search import fees
from scipy.special import ndtri
from scipy.stats import qmc

from core.config import API_BASE_URL, KALSHI_ENV
from data.kalshi_rest import candle_close
from data.kalshi_rest import (
    _get_json,
    _public_pages,
    get_batch_candlesticks,
    get_historical_cutoff,
    get_market_candlesticks,
)

COINS = ("BTC", "ETH", "SOL", "XRP", "HYPE")
HORIZONS = (3, 5, 10)
RACE = "KXCRYPTOLEAD15M"
START = date(2026, 10, 1)
SPLIT = date(2026, 11, 9)
END = date(2026, 11, 27)
FOLDS = [
    (START, date(2026, 10, 15)),
    (date(2026, 10, 15), date(2026, 11, 1)),
    (date(2026, 11, 1), SPLIT),
]
DRAWS = ndtri(qmc.Sobol(5, scramble=True, seed=2941).random_base2(10))


def fetch(root):
    if KALSHI_ENV != "prod":
        raise ValueError("Use production data")
    info = _get_json(f"{API_BASE_URL}/series/{RACE}")["series"]
    if info["fee_type"] != "quadratic" or float(info["fee_multiplier"]) != 1:
        raise ValueError("Unexpected fee")
    cutoff = epoch(get_historical_cutoff()["market_settled_ts"])
    archive = None
    for d in days(START, END - timedelta(days=1)):
        dst = root / "bars" / (d.isoformat() + ".parquet")
        if dst.exists():
            continue
        left = stamp(d)
        markets = _public_pages(
            "/markets",
            "markets",
            {
                "series_ticker": RACE,
                "status": "settled",
                "min_close_ts": left - 1,
                "max_close_ts": left + 86400 - 1,
            },
        )
        if left < cutoff:
            if archive is None:
                archive = _public_pages("/historical/markets", "markets", {"series_ticker": RACE})
            markets.extend(m for m in archive if left <= epoch(m["close_time"]) < left + 86400)
        groups = {}
        records = []
        for m in markets:
            cl = epoch(m["close_time"])
            op = epoch(m["open_time"])
            coin = (m.get("custom_strike") or {}).get("Cryptocurrency")
            if cl - op != 900 or not left <= cl < left + 86400 or coin not in COINS:
                continue
            if (
                "highest return" not in m["rules_primary"].lower()
                or "cfbenchmarks" not in m["rules_secondary"].lower()
            ):
                raise ValueError(m["ticker"])
            groups.setdefault(cl // 7200, {})[m["ticker"]] = (m, coin, cl)
        for group in groups.values():
            recent = [k for k, (m, _, _) in group.items() if epoch(m["settlement_ts"]) >= cutoff]
            lo = min(cl for _, _, cl in group.values()) - 900
            hi = max(cl for _, _, cl in group.values())
            bars = get_batch_candlesticks(recent, lo, hi) if recent else {}
            for ticker, (m, coin, cl) in group.items():
                if ticker not in bars:
                    bars[ticker] = get_market_candlesticks(
                        RACE, ticker, start_ts=cl - 900, end_ts=cl, archived=True
                    )
                for c in bars[ticker]:
                    t = c["end_period_ts"]
                    if not cl - 900 < t < cl:
                        continue
                    b = candle_close(c, "yes_bid")
                    a = candle_close(c, "yes_ask")
                    records.append(
                        (
                            m["event_ticker"],
                            ticker,
                            coin,
                            cl,
                            t,
                            float(m["settlement_value_dollars"]),
                            float(b) if b is not None else np.nan,
                            float(a) if a is not None else np.nan,
                        )
                    )
        f = pd.DataFrame(
            records, columns=["event", "ticker", "coin", "close", "ts", "payout", "bid", "ask"]
        )
        if f.duplicated(["ticker", "ts"]).any():
            raise ValueError("Duplicate bar")
        store_frame(f, dst)
        print(d, len(f), flush=True)


def reference(panel):
    data = []
    for coin in COINS:
        f = pd.read_parquet(panel / "perps" / (coin + ".parquet")).set_index("end_period_ts")
        data.append(((f.bid + f.ask) / 2).where((f.bid > 0) & (f.ask >= f.bid)).rename(coin))
    prices = pd.concat(data, axis=1).sort_index()
    return prices.reindex(np.arange(prices.index.min(), prices.index.max() + 1, 60))


def forecast(binary, current, opening, returns, h):
    good = returns[np.isfinite(returns).all(axis=1)]
    if len(good) < 720 or not np.isfinite(np.r_[current, opening, binary]).all():
        return None
    covariance = np.cov(good, rowvar=False)
    covariance = 0.9 * covariance + 0.1 * np.diag(np.diag(covariance))
    if np.any(np.diag(covariance) <= 0):
        return None
    error = DRAWS @ np.linalg.cholesky(covariance * h).T
    implied = ndtri(np.clip(binary, 0.001, 0.999)) * np.sqrt(h * np.diag(covariance))
    drift = np.log(current / opening)
    means = {"binary": implied, "perp": drift, "joint": (implied + drift) / 2}
    return {
        k: np.bincount(np.argmax(v + error, axis=1), minlength=5) / len(error)
        for k, v in means.items()
    }


def features(root, panel, dates):
    prices = reference(panel)
    ret = np.log(prices).diff().to_numpy()
    bs = pd.read_parquet(
        panel / "features.parquet",
        columns=["ts", "coin", "h", "mid"],
        filters=[("ts", ">=", stamp(dates[0]) - 900), ("ts", "<", stamp(dates[-1]) + 86400)],
    )
    bs = (
        bs[bs.coin.isin(COINS) & bs.h.isin(HORIZONS)]
        .pivot(index="ts", columns="coin", values="mid")
        .reindex(columns=COINS)
    )
    output = []
    raw_events = 0
    eligible = {h: 0 for h in HORIZONS}
    for d in dates:
        f = pd.read_parquet(root / "bars" / (d.isoformat() + ".parquet"))
        raw_events += f.event.nunique()
        for field in ("bid", "ask"):
            f.loc[~((f[field] >= 0) & (f[field] <= 1)), field] = np.nan
        for cl, g in f.groupby("close"):
            ids = g.drop_duplicates("coin").set_index("coin").reindex(COINS)
            if ids.ticker.isna().any() or g.ticker.nunique() != 5:
                continue
            y = ids.payout.to_numpy()
            if not 0.96 <= sum(y) <= 1.00001:
                raise ValueError(f"Unreconciled five-way payout at {cl}")
            b = g.pivot(index="ts", columns="coin", values="bid").reindex(columns=COINS)
            a = g.pivot(index="ts", columns="coin", values="ask").reindex(columns=COINS)
            for h in HORIZONS:
                t = cl - h * 60
                if t not in b.index or t not in bs.index or t not in prices.index:
                    continue
                bid = b.loc[t].to_numpy()
                ask = a.loc[t].to_numpy()
                if not ((bid > 0) & (ask < 1) & (bid < ask)).all():
                    continue
                i = prices.index.get_loc(t)
                if i < 1440:
                    continue
                p = forecast(
                    bs.loc[t].to_numpy(),
                    prices.iloc[i].to_numpy(),
                    prices.iloc[i + h - 15].to_numpy(),
                    ret[i - 1439 : i + 1],
                    h,
                )
                if p is None:
                    continue
                mid = (ask + bid) / 2
                market = mid / mid.sum()
                x = pd.DataFrame(
                    {
                        "ticker": ids.ticker.to_numpy(),
                        "coin": COINS,
                        "close": cl,
                        "ts": t,
                        "h": h,
                        "payout": y,
                        "bid": bid,
                        "ask": ask,
                        "market": market,
                        **p,
                    }
                )
                for delay in (1, 2):
                    x[f"b{delay}"] = b.reindex([t + 60 * delay]).to_numpy()[0]
                    x[f"a{delay}"] = a.reindex([t + 60 * delay]).to_numpy()[0]
                output.append(x)
                eligible[h] += 1
    return pd.concat(output, ignore_index=True), {
        "events_with_bars": raw_events,
        "eligible_by_h": eligible,
    }


def decisions(f, rule, delay=1):
    g = f[f.h == rule["h"]].copy()
    p = (1 - rule["mix"]) * g[rule["model"]] + rule["mix"] * g.market
    yes = p - g.ask - fees(g.ask)
    no = 1 - p - (1 - g.bid) - fees(1 - g.bid)
    g["yes"] = yes >= no
    g["edge"] = np.maximum(yes, no)
    g = g[(g.edge >= rule["edge"]) & (g.ask - g.bid <= rule["spread"] + 1e-8)]
    g = g.sort_values(["close", "edge", "ticker"], ascending=[True, False, True]).drop_duplicates(
        "close"
    )
    g["cap"] = np.where(g.yes, g.ask, 1 - g.bid)
    b = g[f"b{delay}"]
    a = g[f"a{delay}"]
    px = np.where(g.yes, a, 1 - b)
    good = (a > b) & (b >= 0) & (a <= 1) & (px > 0) & (px < 1) & (px <= g.cap + 1e-8)
    return value(g, np.where(good, px, np.nan))


def value(g, px):
    g = g.copy()
    g["fill"] = np.isfinite(px)
    g["price"] = px
    g["fee"] = np.where(g["fill"], fees(px), 0)
    sale = np.where(g.yes, g.payout, 1 - g.payout)
    g["net"] = np.where(g["fill"], sale - px - g.fee, 0)
    g["stress"] = g.net - 0.01 * g["fill"]
    return g


def stats(g, first, end):
    ix = np.arange(stamp(first) // 86400, stamp(end) // 86400)
    daily = g.groupby(g.close // 86400)[["net", "stress"]].sum().reindex(ix, fill_value=0)
    rng = np.random.default_rng(2942)
    starts = rng.integers(len(ix) - 2, size=(5000, int(np.ceil(len(ix) / 3))))
    blocks = (starts[:, :, None] + np.arange(3)).reshape(5000, -1)[:, : len(ix)]
    curve = np.r_[0, g.net.cumsum()]
    return {
        "signals": len(g),
        "fills": int(g["fill"].sum()),
        "fees": float(g.fee.sum()),
        "net": float(g.net.sum()),
        "stress": float(g.stress.sum()),
        "drawdown": float((np.maximum.accumulate(curve) - curve).max()),
        "days": len(ix),
        "positive_days": int((daily.stress > 0).sum()),
        "stressed_daily_ci": np.quantile(
            daily.stress.to_numpy()[blocks].mean(1), [0.025, 0.975]
        ).tolist(),
        "mean_stress": float(daily.stress.mean()),
    }


def select(root, panel):
    raw, coverage = features(root, panel, list(days(START, SPLIT - timedelta(days=1))))
    trials = []
    for model, mix, h, edge, spread in itertools.product(
        ("binary", "perp", "joint"), (0, 0.5), HORIZONS, (0.02, 0.04, 0.08), (0.05, 0.10)
    ):
        rule = {"model": model, "mix": mix, "h": h, "edge": edge, "spread": spread}
        g = decisions(raw, rule)
        folds = []
        for a, b in FOLDS:
            folds.append(stats(g[g.close.between(stamp(a), stamp(b) - 1)], a, b))
        trials.append(
            {
                "rule": rule,
                "folds": folds,
                "worst": min(v["mean_stress"] for v in folds),
                "fills": min(v["fills"] for v in folds),
                "total": sum(v["stress"] for v in folds),
            }
        )
    good = [x for x in trials if x["fills"] >= 10]
    best = max(good or trials, key=lambda x: (x["worst"], x["total"]))
    selection = {
        "winner": best,
        "trials": len(trials),
        "qualified": len(good),
        "coverage": coverage,
    }
    (root / "selection.json").write_text(json.dumps(selection, indent=2) + "\n")
    (root / "all-trials.json").write_text(json.dumps(trials) + "\n")
    print(json.dumps(selection))


def test(root, panel):
    from range_replication import TradeTape

    rule = json.loads((root / "selection.json").read_text())["winner"]["rule"]
    raw, coverage = features(root, panel, list(days(SPLIT, END - timedelta(days=1))))
    f = raw[raw.h == rule["h"]]
    forecasts = {}
    for name, p in (
        ("candidate", (1 - rule["mix"]) * f[rule["model"]] + rule["mix"] * f.market),
        ("race_midpoint", f.market),
    ):
        y = f.payout / f.groupby("close").payout.transform("sum")
        forecasts[name] = {
            "brier_per_race": float(((p - y) ** 2).groupby(f.close).sum().mean()),
            "log_loss_per_race": float(
                (-y * np.log(p.clip(1e-8, 1))).groupby(f.close).sum().mean()
            ),
        }
    report = {"coverage": coverage, "forecasts": forecasts}
    for d in (1, 2):
        g = decisions(raw, rule, d)
        g.to_csv(root / f"ledger-{d}.csv", index=False)
        report[f"bar_{d}m"] = stats(g, SPLIT, END)
    g = decisions(raw, rule)
    tape = TradeTape(root)
    prices = []
    for o in g.itertuples():
        px = tape.price(o.ticker, o.ts + 60, "yes" if o.yes else "no")
        prices.append(px if 0 < px < 1 and px <= o.cap + 1e-8 else np.nan)
    independent = value(g, np.array(prices))
    independent.to_csv(root / "ledger-prints.csv", index=False)
    report["print"] = stats(independent, SPLIT, END)
    (root / "test.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=["fetch", "select", "test"])
    p.add_argument("root", type=Path)
    p.add_argument("--panel", type=Path, default=Path("output/panel"))
    a = p.parse_args()
    if a.action == "fetch":
        fetch(a.root)
    else:
        (select if a.action == "select" else test)(a.root, a.panel)
