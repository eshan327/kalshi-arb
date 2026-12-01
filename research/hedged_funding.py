"""Forward-clock, matched-unit Coinbase spot / Kalshi Perps cash-and-carry."""

import argparse
import json
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import numpy as np
import pandas as pd
from panel_data import days, epoch, get, stamp, store_frame

from core.config import KALSHI_ENV
from data.kalshi_perps import get_perps

PRODUCTS = "https://api.exchange.coinbase.com/products"
PERIODS = {
    "development": (date(2026, 7, 1), date(2026, 9, 30)),
    "confirmation": (date(2026, 10, 1), date(2026, 11, 26)),
}
PRIOR = {"ADA", "BCH", "BNB", "BTC", "DOGE", "ETH", "HYPE", "NEAR", "SOL", "XRP", "ZEC"}


def universe(root):
    path = root / "universe.json"
    if path.exists():
        return json.loads(path.read_text())
    root.mkdir(exist_ok=True, parents=True)
    result = {}
    for m in get_perps("/markets", limit=1000)["markets"]:
        if m["asset_class"] != "Crypto":
            continue
        coin = m["ticker"].removeprefix("KX").removesuffix("PERP")
        r = get(f"{PRODUCTS}/{coin}-USD")
        p = r.json() if r.status_code == 200 else {}
        if r.status_code not in (200, 404):
            r.raise_for_status()
        result[coin] = {
            "ticker": m["ticker"],
            "size": m["contract_size"],
            "minimum": m["minimum_quantity"],
            "available": p.get("status") == "online"
            and p.get("base_currency") == coin
            and not p.get("trading_disabled", False),
            "spot_increment": p.get("base_increment"),
            "spot_min": p.get("min_market_funds"),
        }
    path.write_text(json.dumps(result, indent=2) + "\n")
    return result


def funding(root, coin, m):
    path = root / "funding" / (coin + ".parquet")
    if not path.exists():
        start = stamp(date(2026, 6, 20))
        end = stamp(date(2026, 11, 27))
        rows = []
        for t in range(start, end, 21 * 86400):
            raw = get_perps(
                "/funding_rates/historical",
                ticker=m["ticker"],
                start_ts=t,
                end_ts=min(t + 21 * 86400, end),
            )["funding_rates"]
            rows.extend(
                (epoch(r["funding_time"]), float(r["funding_rate"]), float(r["mark_price"]))
                for r in raw
                if r["market_ticker"] == m["ticker"]
            )
        f = pd.DataFrame(rows, columns=["ts", "rate", "mark"]).drop_duplicates().sort_values("ts")
        if f.ts.duplicated().any() or (f.mark <= 0).any():
            raise ValueError(coin)
        store_frame(f, path)
    return pd.read_parquet(path)


def projected(f, clock):
    right = clock - 3600
    g = f[f.ts.between(right - 7 * 86400 + 1, right)]
    if (
        len(g) < 2
        or g.ts.max() - g.ts.min() < 6 * 86400
        or (g.ts.diff().dropna() > 12 * 3600).any()
    ):
        return None
    return float(g.rate.sum() * 4 * 10000)


def iso(t):
    return datetime.fromtimestamp(t, UTC).isoformat()


def prices(root, coin, m, t):
    path = root / "prices" / coin / f"{t}.json"
    if path.exists():
        return json.loads(path.read_text())
    r = get(
        f"{PRODUCTS}/{coin}-USD/candles",
        params={"start": iso(t - 60), "end": iso(t), "granularity": 60},
    )
    r.raise_for_status()
    spot = next((x for x in r.json() if x[0] == t - 60), None)
    raw = get_perps(
        f"/markets/{m['ticker']}/candlesticks", start_ts=t - 60, end_ts=t, period_interval=1
    )["candlesticks"]
    bar = next((b for b in raw if b["end_period_ts"] == t), {})
    b = (bar.get("bid") or {}).get("close")
    a = (bar.get("ask") or {}).get("close")
    px = {
        "bid": float(b) if b is not None else None,
        "ask": float(a) if a is not None else None,
        "low": float(spot[1]) if spot else None,
        "high": float(spot[2]) if spot else None,
        "volume": float(spot[5]) if spot else None,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(px))
    return px


def tradable(px, m, opening):
    side = "high" if opening else "low"
    q = float(m["size"])
    return (
        px["bid"] is not None
        and px["ask"] is not None
        and 0 < px["bid"] <= px["ask"]
        and px[side] is not None
        and px[side] > 0
        and px["volume"] >= q
        and q * px[side] >= float(m["spot_min"])
        and Decimal(m["size"]) % Decimal(m["spot_increment"]) == 0
        and Decimal(m["minimum"]) <= 1
    )


def trade(coin, m, f, state, t, px):
    start, initial, signal = state
    q = float(m["size"])
    s0 = q * initial["high"]
    s1 = q * px["low"]
    p0, p1 = initial["bid"], px["ask"]
    g = f[f.ts.between(start + 1, t)]
    cash = float((g.rate * g.mark).sum())
    basis = (s1 - s0) + (p0 - p1)
    cost = 0.006 * (s0 + s1) + 0.0012 * (p0 + p1)
    net = basis + cash - cost
    stress = net - 0.0005 * (s0 + s1 + p0 + p1)
    return {
        "coin": coin,
        "entry": start,
        "exit": t,
        "projected_bps": signal,
        "spot0": s0,
        "spot1": s1,
        "perp0": p0,
        "perp1": p1,
        "funding_events": len(g),
        "funding": cash,
        "basis": basis,
        "fees": cost,
        "net": net,
        "stress": stress,
        "net_bps": net / s0 * 10000,
        "stressed_bps": stress / s0 * 10000,
    }


def simulate(root, coin, m, f, period, mode):
    first, last = PERIODS[period]
    state = None
    ledger = []
    attempts = []
    for day in days(first, last):
        clocks = [stamp(day) + 300]
        if day == last:
            clocks.append(stamp(day) + 23 * 3600 + 55 * 60)
        for clock in clocks:
            end = clock == stamp(last) + 23 * 3600 + 55 * 60
            signal = projected(f, clock)
            if state:
                due = (
                    end
                    or clock + 60 - state[0] >= 28 * 86400
                    or (mode == "signal" and signal is not None and signal <= 0)
                )
                if not due:
                    continue
            else:
                if end or signal is None or (mode == "signal" and signal <= 174):
                    continue
            px = prices(root, coin, m, clock + 60)
            ok = tradable(px, m, state is None)
            attempts.append(
                {
                    "coin": coin,
                    "period": period,
                    "mode": mode,
                    "clock": clock,
                    "opening": state is None,
                    "eligible": ok,
                    "signal": signal,
                    "perp_quote": px["bid"] is not None,
                    "spot_bar": px["high"] is not None,
                }
            )
            if not ok:
                continue
            if state:
                ledger.append(trade(coin, m, f, state, clock + 60, px))
                state = None
            else:
                state = (clock + 60, px, signal)
    for x in ledger:
        x.update(period=period, mode=mode)
    terminal = None
    if state:
        clock = stamp(last) + 23 * 3600 + 56 * 60
        px = prices(root, coin, m, clock)
        if px["ask"] is None:
            raise ValueError(f"Missing terminal perpetual ask {coin}")
        # Account for the entire open lot. A spot liquidation worth zero is a conservative recovery scenario.
        bound = trade(coin, m, f, state, clock, {**px, "low": 0.0})
        terminal = {
            "coin": coin,
            "period": period,
            "mode": mode,
            "entry": state[0],
            "end": clock,
            "spot_mark": px["low"],
            "stressed_zero_spot_recovery": bound["stress"],
            "net_zero_spot_recovery": bound["net"],
            "funding": bound["funding"],
        }
        if px["low"] is not None:
            mark = trade(coin, m, f, state, clock, px)
            terminal["net_at_unexecutable_mark"] = mark["net"]
        # Separately audit whether the same lot could be closed within five minutes after deadline.
        for lag in range(1, 6):
            late = prices(root, coin, m, clock + lag * 60)
            if tradable(late, m, False):
                adj = trade(coin, m, f, state, clock + lag * 60, late)
                terminal.update(grace_minutes=lag, late_net=adj["net"], late_stress=adj["stress"])
                break
    return ledger, attempts, terminal


def run(root):
    if KALSHI_ENV != "prod":
        raise ValueError("Use production data")
    univ = universe(root)
    ledger = []
    attempts = []
    unresolved = []
    coverage = {}
    for coin, m in univ.items():
        if not m["available"]:
            continue
        f = funding(root, coin, m)
        coverage[coin] = {
            "events": len(f),
            "first": int(f.ts.min()) if len(f) else None,
            "last": int(f.ts.max()) if len(f) else None,
        }
        for period in PERIODS:
            for mode in ("signal", "always"):
                l, a, u = simulate(root, coin, m, f, period, mode)
                ledger.extend(l)
                attempts.extend(a)
                if u:
                    unresolved.append(u)
        print(coin, len(f), flush=True)
    df = pd.DataFrame(ledger)
    df.to_csv(root / "trades.csv", index=False)
    pd.DataFrame(attempts).to_csv(root / "attempts.csv", index=False)
    result = {
        "universe": univ,
        "funding_coverage": coverage,
        "unresolved": unresolved,
        "scores": {},
    }
    for name, (first, last) in PERIODS.items():
        for mode in ("signal", "always"):
            for group in ("all", "new"):
                sub = df[(df.period == name) & (df["mode"] == mode)]
                if group == "new":
                    sub = sub[~sub.coin.isin(PRIOR)]
                deployed = float(sub.spot0.sum())
                n = (last - first).days + 1
                daily = (
                    sub.groupby(sub.exit // 86400)
                    .stress.sum()
                    .reindex(
                        np.arange(stamp(first) // 86400, stamp(first) // 86400 + n), fill_value=0
                    )
                    .to_numpy()
                )
                rng = np.random.default_rng(2941)
                intervals = {}
                for width in (3, 28):
                    starts = rng.integers(n - width + 1, size=(5000, int(np.ceil(n / width))))
                    idx = (starts[:, :, None] + np.arange(width)).reshape(5000, -1)[:, :n]
                    intervals[str(width)] = np.quantile(daily[idx].mean(1), [0.025, 0.975]).tolist()
                result["scores"][f"{name}-{mode}-{group}"] = {
                    "cycles": len(sub),
                    "assets": sub.coin.nunique(),
                    **{
                        col: round(float(sub[col].sum()), 6)
                        for col in ("spot0", "basis", "funding", "fees", "net", "stress")
                    },
                    "net_bps_on_traded_spot": float(sub.net.sum() / deployed * 10000)
                    if deployed
                    else None,
                    "profitable_cycles": int((sub.stress > 0).sum()),
                    "exit_day_stressed_dollar_ci": intervals,
                }
    for k, score in result["scores"].items():
        period, mode, group = k.split("-")
        missing = [
            x
            for x in unresolved
            if x["period"] == period
            and x["mode"] == mode
            and (group == "all" or x["coin"] not in PRIOR)
        ]
        score["unpriced_terminal_lots"] = len(missing)
        score["net_including_zero_spot_recovery"] = score["net"] + sum(
            x["net_zero_spot_recovery"] for x in missing
        )
        score["stress_including_zero_spot_recovery"] = score["stress"] + sum(
            x["stressed_zero_spot_recovery"] for x in missing
        )
    (root / "summary.json").write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    run(p.parse_args().root)
