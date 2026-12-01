"""Reconcile outstanding simulated Perps lots against subsequent public transactions."""

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
from hedged_funding import epoch
from perps_momentum import history, spot_matrix

from data.kalshi_perps import get_perps, get_perps_pages


def market_path(root, ticker, start):
    end = start + 5 * 3600
    path = root / "exit" / f"{ticker}.json"
    if path.exists():
        return json.loads(path.read_text())
    quotes = get_perps(
        f"/markets/{ticker}/candlesticks", start_ts=start, end_ts=end, period_interval=1
    )["candlesticks"]
    quotes = {int(b["end_period_ts"]): b for b in quotes}
    raw = get_perps_pages(
        "/trades", "trades", ticker=ticker, min_ts=start + 59, max_ts=end
    )
    trades = []
    for t in raw:
        ts = pd.Timestamp(t["created_time"]).timestamp()
        if t.get("is_block_trade") or not start + 60 <= ts < end:
            continue
        bar = quotes.get(int(ts // 60 + 1) * 60, {})
        side = t["taker_side"]
        key, field = ("ask", "high") if side == "bid" else ("bid", "low")
        adverse = (bar.get(key) or {}).get(field)
        if adverse is None or float(adverse) <= 0:
            continue
        trades.append(
            (
                ts,
                t["trade_id"],
                side,
                int(float(t["count"])),
                float(t["price"]),
                float(adverse),
            )
        )
    rates = get_perps(
        "/funding_rates/historical", ticker=ticker, start_ts=start, end_ts=end
    )["funding_rates"]
    last = quotes[end]
    data = {
        "trades": sorted(trades),
        "rates": sorted(
            (
                epoch(t["funding_time"]),
                float(t["mark_price"]) * float(t["funding_rate"]),
            )
            for t in rates
            if start < epoch(t["funding_time"]) <= end and t["market_ticker"] == ticker
        ),
        "terminal_bid": float(last["bid"]["close"]),
        "terminal_ask": float(last["ask"]["close"]),
    }
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(data))
    return data


def close_lots(q, mid, data):
    rows = []
    rates = iter(data["rates"])
    nxt = next(rates, None)
    funding = fees = stress = adjustment = 0.0
    for ts, trade_id, side, count, price, adverse in data["trades"]:
        while nxt and nxt[0] <= ts:
            funding -= q * nxt[1]
            nxt = next(rates, None)
        if not q:
            break
        buy = q < 0
        if count < 1 or side != ("bid" if buy else "ask"):
            continue
        delta = min(abs(q), count) * (1 if buy else -1)
        px = max(price, adverse) if buy else min(price, adverse)
        adjustment += delta * (mid - px)
        fees += abs(delta) * px * 0.0012
        stress += abs(delta) * px * 0.0005
        q += delta
        rows.append(
            {
                "time": ts,
                "trade_id": trade_id,
                "delta": delta,
                "price": px,
                "remaining": q,
            }
        )
    while nxt:
        funding -= q * nxt[1]
        nxt = next(rates, None)
    close_mark = data["terminal_bid"] if q > 0 else data["terminal_ask"]
    adjustment += q * (close_mark - mid)
    reserve = abs(q) * close_mark * 0.0017
    return rows, {
        "remaining": q,
        "funding": funding,
        "fees": fees,
        "extra": stress,
        "reserve": reserve,
        "net_change": adjustment + funding - fees,
        "stressed_change": adjustment + funding - fees - stress - reserve,
    }


def reconcile(root, carry, launch=False):
    start = int(
        pd.Timestamp("2026-07-06 23:00Z" if launch else "2026-11-26 23:00Z").timestamp()
    )
    universe = json.loads((carry / "universe.json").read_text())
    transfer = json.loads((root / "transfer.json").read_text())
    if not launch:
        transfer.update(json.loads((root / "transfer-15s.json").read_text()))
    selected = {k: v for k, v in transfer.items() if "prints" in k}
    if (root / "gated.json").exists():
        selected.update(json.loads((root / "gated.json").read_text()))
    coins = sorted({c for v in selected.values() for c in v["terminal_inventory"]})
    with ThreadPoolExecutor(3) as pool:
        tape = dict(
            zip(
                coins,
                pool.map(
                    lambda c: market_path(root, universe[c]["ticker"], start), coins
                ),
                strict=True,
            )
        )
    frames = {
        p.stem: pd.read_parquet(p).set_index("ts")
        for p in (root / "exchange").glob("*.parquet")
    }
    audit = {}
    rows = []
    for strat, orig in selected.items():
        eq = pd.read_csv(root / f"equity-{strat}.csv")
        fills = pd.read_csv(root / f"fills-{strat}.csv")
        net = eq.net.iat[-1]
        stress = eq.stress.iat[-1]
        diagnostics = {}
        per_coin = {}
        exposure = pd.Series(0.0, index=eq.clock)
        for c, f in fills.groupby("coin"):
            f = f[f.done != 0]
            daily = (
                f.groupby("clock").done.sum().reindex(eq.clock, fill_value=0).cumsum()
            )
            quotes = frames[c].reindex(daily.index, method="ffill")
            mids = quotes[["bid", "ask"]].mean(axis=1)
            exposure += daily * mids.fillna(0)
            rates = pd.read_parquet(carry / "funding" / f"{c}.parquet")
            flows = rates[rates.ts.between(eq.clock.iat[0] + 1, start)].sort_values(
                "ts"
            )
            prior = daily.reindex(flows.ts - 1, method="ffill").fillna(0).to_numpy()
            funding = -np.sum(prior * flows.mark * flows.rate)
            pnl = (
                -(f.done * f.price).sum()
                - 0.0017 * (f.done.abs() * f.price).sum()
                + daily.iat[-1] * mids.iat[-1]
                + funding
            )
            if c in orig["terminal_inventory"]:
                q = orig["terminal_inventory"][c]["lots"]
                if q != daily.iat[-1]:
                    raise ValueError(c)
                log, result = close_lots(q, mids.iat[-1], tape[c])
                rows.extend(dict(strategy=strat, coin=c, **row) for row in log)
                diagnostics[c] = {
                    **result,
                    "starting_lots": q,
                    "last_fill_minutes": (log[-1]["time"] - start) / 60
                    if log
                    else None,
                }
                net += result["net_change"]
                stress += result["stressed_change"]
                pnl += result["stressed_change"]
            per_coin[c] = float(pnl)
        if abs(sum(per_coin.values()) - stress) > 1e-5:
            raise ValueError(
                (strat, "attribution mismatch", stress, sum(per_coin.values()))
            )
        daily = np.diff(np.r_[0, eq.stress.to_numpy()])
        daily[-1] += stress - eq.stress.iat[-1]
        cis = {}
        for b in (3, 28):
            rng = np.random.default_rng(2943)
            starts = rng.integers(
                len(daily) - b + 1, size=(5000, int(np.ceil(len(daily) / b)))
            )
            idx = (starts[:, :, None] + np.arange(b)).reshape(5000, -1)[:, : len(daily)]
            cis[str(b)] = np.quantile(daily[idx].mean(axis=1), [0.025, 0.975]).tolist()
        audit[strat] = {
            "net": net,
            "stressed": stress,
            "daily_ci": cis,
            "closeout": diagnostics,
            "daily_net_exposure": {
                "minimum": exposure.min(),
                "mean": exposure.mean(),
                "maximum": exposure.max(),
            },
            "stressed_pnl_by_coin": per_coin,
        }
    if not launch:
        audit["2026_spot_bridge"] = history(
            spot_matrix(root), 28, "relative", date(2026, 1, 1), date(2026, 7, 7)
        )
    pd.DataFrame(rows).to_csv(root / "liquidation-fills.csv", index=False)
    (root / "liquidation.json").write_text(json.dumps(audit, indent=2) + "\n")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    p.add_argument("--carry", type=Path, default=Path("output/hedged-funding"))
    p.add_argument("--launch", action="store_true")
    a = p.parse_args()
    if a.launch:
        reconcile(a.root / "launch", a.root / "launch" / "carry", launch=True)
    else:
        reconcile(a.root, a.carry)
