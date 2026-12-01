"""Test dated, capped one-week momentum and funding portfolios on actual Kalshi execution data."""

import argparse
import json
import math
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd
from hedged_funding import projected
from momentum_paper_exit import cash
from perps_momentum import spot_matrix, tape_fill

from data.kalshi_perps import get_perps, get_perps_pages

WEEK = 7 * 86400
NAMES = ("momentum", "carry", "combined", "inverse")


def ranks(mom, carry):
    both = pd.concat([mom.rename("mom"), carry.rename("carry")], axis=1).dropna()
    return {
        "momentum": mom.dropna(),
        "carry": carry.dropna(),
        "inverse": -mom.dropna(),
        "combined": both.rank(pct=True).mean(axis=1),
    }


def targets(scores, mids):
    scores = scores.dropna().sort_index().sort_values(kind="stable")
    if len(scores) < 4 or scores.max() == scores.min():
        return {}
    return {
        c: side * math.floor(100 / mids[c])
        for group, side in ((scores.index[:2], -1), (scores.index[-2:], 1))
        for c in group
    }


def observed_entry(data, side, lots, quote, budget=100.0):
    count = 0
    cost = 0.0
    for _, _, aggressor, qty, p in data:
        if aggressor != ("bid" if side > 0 else "ask"):
            continue
        px = max(quote, p) if side > 0 else min(quote, p)
        n = min(lots - count, int(qty), math.floor((budget - cost + 1e-10) / px))
        if n > 0:
            count += n
            cost += n * px
        if count == lots:
            break
    return count, cost / count if count else None


class Venue:
    def __init__(self, root, base, carry):
        self.book = lru_cache(maxsize=2048)(self.book)
        self.minute = lru_cache(maxsize=2048)(self.minute)
        self.exit_window = lru_cache(maxsize=2048)(self.exit_window)
        self.leg = lru_cache(maxsize=8192)(self.leg)
        self.root = root
        self.base = base
        self.universe = {
            c: x
            for c, x in json.loads((carry / "universe.json").read_text()).items()
            if x["available"] and float(x["minimum"]) <= 1
        }
        self.spot = spot_matrix(base)
        self.quotes = {}
        self.funding = {}
        for c in self.universe:
            f = pd.concat(
                [pd.read_parquet(r / "exchange" / f"{c}.parquet") for r in (base / "launch", base)]
            )
            self.quotes[c] = f.drop_duplicates("ts", keep="last").set_index("ts").sort_index()
            f = pd.concat(
                [
                    pd.read_parquet(r / "funding" / f"{c}.parquet")
                    for r in (base / "launch" / "carry", carry)
                ]
            )
            self.funding[c] = (
                f.drop_duplicates("ts", keep="last").sort_values("ts").reset_index(drop=True)
            )

    def cached(self, path, fetch):
        if not path.exists():
            value = fetch()
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".pending")
            tmp.write_text(json.dumps(value))
            tmp.replace(path)
        return json.loads(path.read_text())

    def base_at(self, ts):
        return (
            self.base / "launch"
            if ts < int(pd.Timestamp("2026-07-07", tz="UTC").timestamp())
            else self.base
        )

    def book(self, c, ts):
        ticker = self.universe[c]["ticker"]
        path = self.base_at(ts) / "gated_quotes" / ticker / f"{ts}.json"

        def fetch():
            rows = get_perps(
                f"/markets/{ticker}/candlesticks", start_ts=ts - 60, end_ts=ts, period_interval=1
            )["candlesticks"]
            bar = next((r for r in rows if r["end_period_ts"] == ts), {})
            return [(bar.get(k) or {}).get("close") for k in ("bid", "ask")]

        b, a = self.cached(path, fetch)
        return (float(b), float(a)) if b and a and 0 < float(b) <= float(a) else (None, None)

    def minute(self, c, ts):
        ticker = self.universe[c]["ticker"]
        root = self.base_at(ts)
        path = root / "tape" / ticker / f"{ts}.json"
        if not path.exists():
            tape_fill(root, ticker, ts, 1, 1.0)
        return json.loads(path.read_text())

    def exit_window(self, c, ts, seconds):
        ticker = self.universe[c]["ticker"]
        end = ts + seconds

        def fetch():
            bars = get_perps(
                f"/markets/{ticker}/candlesticks", start_ts=ts, end_ts=end, period_interval=1
            )["candlesticks"]
            books = {x["end_period_ts"]: x for x in bars}
            if seconds == 60:
                trades = self.minute(c, ts)
            else:
                raw = get_perps_pages("/trades", "trades", ticker=ticker, min_ts=ts - 1, max_ts=end)
                trades = sorted(
                    (
                        pd.Timestamp(r["created_time"]).timestamp(),
                        r["trade_id"],
                        r["taker_side"],
                        int(float(r["count"])),
                        float(r["price"]),
                    )
                    for r in raw
                    if not r.get("is_block_trade")
                )
            out = []
            for at, _, side, n, px in trades:
                if not ts <= at < end or n < 1:
                    continue
                bar = books.get((int(at) // 60 + 1) * 60, {})
                adverse = (bar.get("ask" if side == "bid" else "bid") or {}).get(
                    "high" if side == "bid" else "low"
                )
                if adverse and float(adverse) > 0:
                    out.append(
                        [
                            at,
                            side,
                            n,
                            max(px, float(adverse)) if side == "bid" else min(px, float(adverse)),
                        ]
                    )
            return out

        return self.cached(self.root / "exit" / c / f"{ts}-{seconds}.json", fetch)

    def exit(self, c, ts, side, lots, check):
        b, a = self.book(c, ts)
        if check == "quote" and b:
            return [(ts, lots, b if side > 0 else a, False)]
        left = lots
        result = []
        lo = ts
        for minutes in (1, 4, 15, 40, 60, 60, 60, 60):
            for at, aggressor, size, px in self.exit_window(c, lo, minutes * 60):
                if aggressor != ("ask" if side > 0 else "bid"):
                    continue
                n = min(size, left)
                result.append((at, n, px, False))
                left -= n
                if not left:
                    return result
            lo += minutes * 60
        b, a = self.book(c, lo)
        if not b:
            raise ValueError(f"Missing terminal mark {c} {lo}")
        result.append((lo, left, b if side > 0 else a, True))
        return result

    def leg(self, c, t, target, check):
        side = 1 if target > 0 else -1
        first = t + 3600
        arrival = first + 120
        active = sum(
            n for _, _, s, n, _ in self.minute(c, first) if s == ("bid" if side > 0 else "ask")
        )
        b, a = self.book(c, arrival)
        px = a if side > 0 else b
        cap = min(abs(target), active, math.floor(100 / px)) if px else 0
        qty, entry = (
            (cap, px)
            if check == "quote"
            else observed_entry(self.minute(c, arrival), side, cap, px)
            if cap
            else (0, None)
        )
        base = {
            "target": target,
            "prior_volume": active,
            "submitted": cap,
            "qty": qty,
            "entry": entry,
            "notional": 0.0,
            "net": 0.0,
            "stress": 0.0,
            "funding": 0.0,
            "fees": 0.0,
            "residual": 0,
            "coverage_gap": False,
            "exit_minutes": 0.0,
        }
        if not qty:
            return base
        base["notional"] = qty * entry
        rates = self.funding[c]
        for at, n, price, mark in self.exit(c, arrival + WEEK, side, qty, check):
            flow = rates[rates.ts.between(arrival + 1, int(at))]
            gaps = np.diff(np.r_[arrival, flow.ts.values, at])
            if gaps.max() > 12 * 3600:
                base["coverage_gap"] = True
            v = cash(side * n, entry, price, (flow.rate * flow.mark).to_numpy())
            for key in ("net", "funding", "fees"):
                base[key] += v[key]
            base["stress"] += v["stressed"]
            base["residual"] += n if mark else 0
            base["exit_minutes"] = max(base["exit_minutes"], (at - arrival - WEEK) / 60)
        return base

    def selections(self, t):
        marks = {}
        for c, frame in self.quotes.items():
            if t not in frame.index:
                continue
            b, a = frame.loc[t, ["bid", "ask"]]
            mid = (a + b) / 2
            if (a - b) / mid <= 0.01:
                marks[c] = mid
        returns = self.spot.reindex(index=[t - 28 * 86400, t], columns=list(marks))
        mom = returns.iloc[1] / returns.iloc[0] - 1
        carry = pd.Series({c: projected(self.funding[c], t) for c in marks}, dtype=float)
        return {k: targets(v, marks) for k, v in ranks(mom, -carry).items()}


def summarize(ledger, days):
    summary = []
    for (weekday, name, check), f in ledger.groupby(["weekday", "strategy", "check"]):
        active = days[weekday]
        weekly = f.groupby("clock").stress.sum().reindex(active, fill_value=0)
        by_coin = f.groupby("coin").stress.sum()
        block = 3
        rng = np.random.default_rng(302)
        draws = rng.integers(len(active) - block + 1, size=(5000, math.ceil(len(active) / block)))
        ids = (draws[:, :, None] + np.arange(block)).reshape(5000, -1)[:, : len(active)]
        summary.append(
            {
                "weekday": weekday,
                "strategy": name,
                "check": check,
                "weeks": len(active),
                "traded_weeks": int(f.loc[f.qty > 0, "clock"].nunique()),
                "lots": int(f.qty.sum()),
                "net": f.net.sum(),
                "stress": f.stress.sum(),
                "fees": f.fees.sum(),
                "funding": f.funding.sum(),
                "max_cohort_gross": f.groupby("clock").notional.sum().max(),
                "residual": int(f.residual.sum()),
                "funding_gap_legs": int(f.coverage_gap.sum()),
                "top_asset": by_coin.idxmax(),
                "ex_top": by_coin.sum() - by_coin.max(),
                "weekly_ci": np.quantile(weekly.to_numpy()[ids].mean(1), [0.025, 0.975]).tolist(),
                "by_coin": by_coin.to_dict(),
            }
        )
    return summary


def run(root, base, carry):
    root.mkdir(exist_ok=True, parents=True)
    v = Venue(root, base, carry)
    rows = []
    days = {}
    for weekday, frequency in (("Monday", "W-MON"), ("Wednesday", "W-WED")):
        dates = pd.date_range("2026-06-01", "2026-11-19", freq=frequency, tz="UTC")
        days[weekday] = [int(d.timestamp()) for d in dates]
        for t in days[weekday]:
            for strategy, selections in v.selections(t).items():
                for c, q in selections.items():
                    if not q:
                        continue
                    for check in ("quote", "print"):
                        leg = v.leg(c, t, q, check)
                        rows.append(
                            dict(
                                weekday=weekday,
                                clock=t,
                                strategy=strategy,
                                coin=c,
                                check=check,
                                **leg,
                            )
                        )
            print(weekday, pd.Timestamp(t, unit="s", tz="UTC").date(), flush=True)
    f = pd.DataFrame(rows)
    f.to_csv(root / "weekly-orders.csv", index=False)
    (root / "weekly.json").write_text(json.dumps(summarize(f, days), indent=2) + "\n")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, default=Path("output/cross-market"))
    p.add_argument("--base", type=Path, default=Path("output/perps-momentum"))
    p.add_argument("--carry", type=Path, default=Path("output/hedged-funding"))
    a = p.parse_args()
    run(a.out, a.base, a.carry)
