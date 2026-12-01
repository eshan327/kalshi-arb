"""Replay a range NO plus two threshold hedges on the same CF expiry."""

import argparse
import itertools
import json
from pathlib import Path

import numpy as np
import pandas as pd
from panel_data import epoch, stamp, store_frame
from panel_search import fees

from core.config import API_BASE_URL, KALSHI_ENV
from data.kalshi_rest import candle_close
from data.kalshi_rest import (
    _get_json,
    _public_pages,
    get_historical_cutoff,
    get_market_candlesticks,
    get_market_trades,
)

DEVELOP = list(pd.date_range("2026-11-02", "2026-11-08").date)
CONFIRM = list(pd.date_range("2026-11-09", "2026-11-15").date) + list(
    pd.date_range("2026-11-23", "2026-11-26").date
)
PRICE_COLUMNS = [
    "asset",
    "series",
    "ticker",
    "close",
    "kind",
    "floor",
    "cap",
    "result",
    "ts",
    "bid",
    "ask",
]


def valid_terms(m, asset):
    r = m.get("rules_primary", "").lower()
    index = (
        "bitcoin real-time index (brti)" if asset == "BTC" else "ethereum real-time index (erti)"
    )
    return index in r and "sixty seconds" in r and "cf benchmarks" in r


def fetch(root):
    if KALSHI_ENV != "prod":
        raise ValueError("Use production history")
    cutoff = epoch(get_historical_cutoff()["market_settled_ts"])
    for series in ("KXBTC", "KXBTCD", "KXETH", "KXETHD"):
        info = _get_json(f"{API_BASE_URL}/series/{series}")["series"]
        if info["fee_type"] != "quadratic" or float(info["fee_multiplier"]) != 1:
            raise ValueError(series)
    archive = {}
    for d in DEVELOP + CONFIRM:
        for asset in ("BTC", "ETH"):
            for suffix in ("", "D"):
                series = "KX" + asset + suffix
                dst = root / "quotes" / f"{d}-{series}.parquet"
                if dst.exists():
                    continue
                left = stamp(d)
                right = left + 86400
                rows = _public_pages(
                    "/markets",
                    "markets",
                    {
                        "series_ticker": series,
                        "status": "settled",
                        "min_close_ts": left - 1,
                        "max_close_ts": right - 1,
                        "limit": 1000,
                    },
                )
                if left < cutoff:
                    if series not in archive:
                        archive[series] = _public_pages(
                            "/historical/markets",
                            "markets",
                            {"series_ticker": series, "limit": 1000},
                        )
                    rows.extend(
                        m for m in archive[series] if left <= epoch(m["close_time"]) < right
                    )
                events = {}
                for m in rows:
                    cl = epoch(m["close_time"])
                    if (
                        not left <= cl < right
                        or cl % 3600
                        or m["strike_type"] != ("greater" if suffix else "between")
                    ):
                        continue
                    if not valid_terms(m, asset):
                        continue
                    events.setdefault((cl, m["event_ticker"]), {})[m["ticker"]] = m
                records = []
                for (cl, event), meta in sorted(events.items()):
                    if all(epoch(m["settlement_ts"]) < cutoff for m in meta.values()):
                        groups = {
                            k: get_market_candlesticks(
                                series, k, start_ts=cl - 16 * 60, end_ts=cl - 60, archived=True
                            )
                            for k in meta
                        }
                    else:
                        payload = _get_json(
                            f"{API_BASE_URL}/series/{series}/events/{event}/candlesticks",
                            params={
                                "start_ts": cl - 16 * 60,
                                "end_ts": cl - 60,
                                "period_interval": 1,
                            },
                        )
                        if payload["adjusted_end_ts"] < cl - 60:
                            raise ValueError(f"Truncated history {event}")
                        groups = dict(
                            zip(
                                payload["market_tickers"],
                                payload["market_candlesticks"],
                                strict=True,
                            )
                        )
                        if not meta.keys() <= groups.keys():
                            raise ValueError(f"Missing market group {event}")
                    for ticker, m in meta.items():
                        if m["result"] not in ("yes", "no"):
                            raise ValueError(ticker)
                        for c in groups[ticker]:
                            t = c["end_period_ts"]
                            if not cl - 15 * 60 <= t < cl:
                                continue
                            b = candle_close(c, "yes_bid")
                            a = candle_close(c, "yes_ask")
                            records.append(
                                (
                                    asset,
                                    series,
                                    ticker,
                                    cl,
                                    m["strike_type"],
                                    m["floor_strike"],
                                    m.get("cap_strike"),
                                    int(m["result"] == "yes"),
                                    t,
                                    float(b) if b is not None else np.nan,
                                    float(a) if a is not None else np.nan,
                                )
                            )
                f = pd.DataFrame(records, columns=PRICE_COLUMNS)
                if f.duplicated(["ticker", "ts"]).any():
                    raise ValueError("Duplicate quotes")
                store_frame(f, dst)
                print(d, series, len(events), len(f), flush=True)


def event_terms(f):
    terms = f.drop_duplicates("ticker").set_index("ticker")
    thresholds = terms[terms.kind == "greater"].sort_values("floor")
    bands = terms[terms.kind == "between"].sort_index()
    levels = thresholds.floor.to_numpy(float)
    if len(levels) != len(np.unique(levels)):
        raise ValueError("Duplicate threshold")
    lower = np.searchsorted(levels, bands.floor.to_numpy(float), side="left") - 1
    higher = np.searchsorted(levels, bands.cap.to_numpy(float), side="left")
    keep = (lower >= 0) & (higher < len(levels))
    twins = pd.DataFrame(
        {
            "range": bands.index[keep],
            "lower": thresholds.index[lower[keep]],
            "upper": thresholds.index[higher[keep]],
        }
    )
    return terms, twins


def makercost(p):
    return np.ceil(175 * np.asarray(p) * (1 - np.asarray(p)) - 1e-9) / 10000


def quotes(f):
    bid = f.pivot(index="ts", columns="ticker", values="bid")
    ask = f.pivot(index="ts", columns="ticker", values="ask")
    valid = (bid >= 0) & (ask <= 1) & (bid < ask)
    return bid.where(valid), ask.where(valid)


def choose(q, twins, mode):
    b, a = q
    r, l, u = (twins[k].to_numpy() for k in ("range", "lower", "upper"))

    def px(s, k):
        return s.reindex(k).to_numpy(dtype=float)

    ok = np.ones(len(r), dtype=bool)
    for k in (r, l, u):
        ok &= (px(b, k) > 0) & (px(a, k) < 1) & (px(b, k) < px(a, k))
    x = 1 - px(a if mode == "post" else b, r)
    y = px(a, l)
    z = 1 - px(b, u)
    net = 2 - x - y - z - (makercost(x) if mode == "post" else fees(x)) - fees(y) - fees(z)
    good = np.flatnonzero(ok & (net >= 0.02 - 1e-8))
    if not len(good):
        return None
    j = good[np.argmax(net[good])]
    return [(r[j], "no", x[j]), (l[j], "yes", y[j]), (u[j], "no", z[j])], float(net[j])


class TradeTape:
    def __init__(self, root):
        self.root = root / "trades"
        self.cutoff = epoch(get_historical_cutoff()["trades_created_ts"])

    def read(self, ticker, start, end):
        path = self.root / ticker / f"{start}-{end}.json"
        if not path.exists():
            raw = get_market_trades(ticker=ticker, min_ts=start, max_ts=end, cutoff_ts=self.cutoff)
            rows = sorted(
                (
                    pd.Timestamp(x["created_time"]).timestamp(),
                    x["trade_id"],
                    x["taker_side"],
                    float(x["yes_price_dollars"]),
                    float(x["count_fp"]),
                )
                for x in raw
                if start <= pd.Timestamp(x["created_time"]).timestamp() < end
                and float(x["count_fp"]) >= 1
            )
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(rows))
        return json.loads(path.read_text())

    def price(self, ticker, clock, side):
        for _, _, aggressor, p, _ in self.read(ticker, clock, clock + 2):
            if side == aggressor:
                return p if side == "yes" else 1 - p
        return np.nan


def simulate(legs, mode, t, bid, ask, terms, tape, confirmation):
    arrival = t + 60
    posted = False
    rows = []
    if mode == "post":
        ticker, _, limit = legs[0]
        trigger = next(
            (
                a
                for a, _, s, p, _ in tape.read(ticker, t + 1, t + 61)
                if s == "yes" and p > 1 - limit + 1e-8
            ),
            None,
        )
        if trigger is None:
            return rows
        posted = True
        arrival = (int(trigger) // 60 + 1) * 60
    for i, (ticker, side, cap) in enumerate(legs):
        if i == 0 and posted:
            p = cap
        elif confirmation:
            p = tape.price(ticker, arrival, side)
        else:
            table = ask if side == "yes" else bid
            px = (
                table.at[arrival, ticker]
                if arrival in table.index and ticker in table.columns
                else np.nan
            )
            p = px if side == "yes" else 1 - px
        if not np.isfinite(p) or not 0 < p < 1 or (mode == "cross" and p > cap + 1e-8):
            continue
        fee = float(makercost(p) if i == 0 and posted else fees(p))
        pay = float(terms.at[ticker, "result"])
        if side == "no":
            pay = 1 - pay
        rows.append(
            {"ticker": ticker, "side": side, "leg": i, "price": p, "fee": fee, "net": pay - p - fee}
        )
    return rows


def outcome(rows):
    return {
        "fills": len(rows),
        "net": sum(r["net"] for r in rows),
        "stress": sum(r["net"] - 0.01 for r in rows),
        "fees": sum(r["fee"] for r in rows),
        "unhedged": sum(r["net"] for r in rows if r["leg"] == 0),
    }


def report(df, dates):
    ix = np.array([stamp(d) // 86400 for d in dates])
    daily = df.groupby(df.clock // 86400).stress.sum().reindex(ix, fill_value=0)
    # Blocks may only start within continuous parts of the test calendar.
    starts = np.flatnonzero((ix[2:] - ix[:-2]) == 2)
    gen = np.random.default_rng(2941)
    blocks = gen.choice(starts, size=(5000, int(np.ceil(len(ix) / 3))))
    indices = (blocks[:, :, None] + np.arange(3)).reshape(5000, -1)[:, : len(ix)]
    return {
        "signals": len(df),
        "filled_legs": int(df.fills.sum()),
        "packages": int((df.fills == 3).sum()),
        "partial": int(df.fills.between(1, 2).sum()),
        "net": float(df.net.sum()),
        "stressed": float(df.stress.sum()),
        "fees": float(df.fees.sum()),
        "range_leg_only": float(df.unhedged.sum()),
        "positive_days": int((daily > 0).sum()),
        "days": len(ix),
        "stressed_mean_daily_ci": np.quantile(
            daily.to_numpy(dtype=float)[indices].mean(1), [0.025, 0.975]
        ).tolist(),
    }


def score(root):
    tape = TradeTape(root)
    records = []
    counts = {}
    for d in DEVELOP + CONFIRM:
        for asset in ("BTC", "ETH"):
            f = pd.concat(
                [pd.read_parquet(root / "quotes" / f"{d}-KX{asset}{s}.parquet") for s in ("", "D")]
            )
            for cl, g in f.groupby("close"):
                terms, twins = event_terms(g)
                bid, ask = quotes(g)
                if twins.empty:
                    continue
                y = terms.result
                total = (
                    1
                    - y.reindex(twins["range"]).to_numpy()
                    + y.reindex(twins.lower).to_numpy()
                    + 1
                    - y.reindex(twins.upper).to_numpy()
                )
                if (total < 2).any():
                    raise ValueError(f"Settlement inconsistent with replication {cl} {asset}")
                key = "development" if d in DEVELOP else "confirmation"
                counts[key] = counts.get(key, 0) + 1
                for mode in ("cross", "post"):
                    for h in (15, 10, 5):
                        t = cl - 60 * h
                        if t not in bid.index:
                            continue
                        selection = choose((bid.loc[t], ask.loc[t]), twins, mode)
                        if selection is None:
                            continue
                        legs, edge = selection
                        for check in ("bar", "print"):
                            fills = simulate(legs, mode, t, bid, ask, terms, tape, check == "print")
                            records.append(
                                dict(
                                    period=key,
                                    asset=asset,
                                    clock=t,
                                    mode=mode,
                                    check=check,
                                    margin=edge,
                                    order=json.dumps(legs),
                                    executions=json.dumps(fills),
                                    **outcome(fills),
                                )
                            )
                        break
        print(d, "scored", flush=True)
    cols = [
        "period",
        "asset",
        "clock",
        "mode",
        "check",
        "margin",
        "order",
        "executions",
        "fills",
        "net",
        "stress",
        "fees",
        "unhedged",
    ]
    df = pd.DataFrame(records, columns=cols)
    df.to_csv(root / "ledger.csv", index=False)
    stats = {"eligible_expiries": counts}
    for part, dates in [("development", DEVELOP), ("confirmation", CONFIRM)]:
        for mode, check in itertools.product(("post", "cross"), ("bar", "print")):
            sub = df[(df.period == part) & (df["mode"] == mode) & (df.check == check)]
            stats[f"{part}-{mode}-{check}"] = report(sub, dates)
    (root / "summary.json").write_text(json.dumps(stats, indent=2) + "\n")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=["fetch", "score"])
    p.add_argument("root", type=Path)
    a = p.parse_args()
    (fetch if a.action == "fetch" else score)(a.root)
