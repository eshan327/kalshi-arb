"""Reconcile residual inventory against subsequent public transactions after the timed exit."""

from pathlib import Path

import numpy as np
import pandas as pd
from panel_data import store_frame
from perps_portability import BASE
from quarterly_carry import archive

from data.kalshi_perps import get_perps, get_perps_pages

from .data import PERPS, ROOT, stamp


def source(c, start):
    dest = ROOT / "unwind" / f"{c}-{start}.parquet"
    if dest.exists():
        return pd.read_parquet(dest)
    rows = []
    notional = {"ask": 0.0, "bid": 0.0}
    t = start
    for minutes in (1, 4, 10, 15, 30, 60, 60, 60, 60, 120, 120, 240, 240, 360):
        end = t + minutes * 60
        ticks = get_perps_pages("/trades", "trades", ticker=f"KX{c}PERP", min_ts=t - 1, max_ts=end)
        if ticks:
            bars = get_perps(
                f"/markets/KX{c}PERP/candlesticks", start_ts=t, end_ts=end, period_interval=1
            )["candlesticks"]
            book = {int(x["end_period_ts"]): x for x in bars}
            seen = set()
            for r in sorted(ticks, key=lambda x: (x["created_time"], x["trade_id"])):
                ts = pd.Timestamp(r["created_time"]).timestamp()
                if not t <= ts < end or r.get("is_block_trade") or r["trade_id"] in seen:
                    continue
                seen.add(r["trade_id"])
                side = r["taker_side"]
                buy = side == "bid"
                k = "ask" if buy else "bid"
                mark = (book.get((int(ts) // 60 + 1) * 60, {}).get(k) or {}).get(
                    "high" if buy else "low"
                )
                if mark is None:
                    continue
                px = (max if buy else min)(float(mark), float(r["price"]))
                lots = int(float(r["count"]))
                if px > 0 and lots > 0:
                    rows.append((ts, side, lots, px))
                    notional[side] += lots * px
        t = end
        if min(notional.values()) >= 1250:
            break
    g = pd.DataFrame(rows, columns=["ts", "side", "lots", "px"])
    store_frame(g, dest)
    return g


def bn_day(c, day):
    sym = c + "USDT"
    return archive(
        ROOT / "reference",
        f"{BASE}/futures/um/daily/klines/{sym}/1m/{sym}-1m-{day}.zip",
        [0, 1, 2, 3, 4, 5, 9],
        ["ts", "open", "high", "low", "close", "volume", "buy"],
    ).set_index("ts")


def terminal_inputs(period, coins=PERPS, start=None):
    if start is None:
        start = stamp("2026-11-01")
    day = str(pd.Timestamp(start, unit="s", tz="UTC").date())
    all_ticks = []
    rates = []
    for c in coins:
        if period == "kalshi":
            all_ticks.append(source(c, start))
            f = (
                pd.read_parquet(Path("output/hedged-funding/funding") / (c + ".parquet"))
                .set_index("ts")
                .sort_index()
            )
        else:
            g = bn_day(c, day).iloc[:120]
            all_ticks.append(
                pd.concat(
                    [
                        pd.DataFrame({"ts": g.index, "side": side, "lots": qty, "px": px})
                        for side, qty, px in (
                            ("bid", g.buy, g.high),
                            ("ask", g.volume - g.buy, g.low),
                        )
                    ],
                    ignore_index=True,
                ).sort_values("ts")
            )
            p = ROOT / "funding" / c / (day[:7] + ".parquet")
            f = pd.read_parquet(p).set_index("ts").sort_index() if p.exists() else None
        rates.append(f)
    return all_ticks, rates


def nov_funding(c):
    from panel_data import get

    path = ROOT / "unwind" / (c + "-nov-funding.parquet")
    if not path.exists():
        sym = c + "USDT"
        start = stamp("2026-11-01")
        r = get(
            "https://fapi.binance.com/fapi/v1/fundingRate",
            params={
                "symbol": sym,
                "startTime": start * 1000,
                "endTime": (start + 86400) * 1000,
                "limit": 1000,
            },
        )
        if r.status_code == 451:
            return pd.DataFrame(columns=["rate", "mark"], index=pd.Index([], dtype="int64"))
        r.raise_for_status()
        g = pd.DataFrame(
            [
                {
                    "ts": int(v["fundingTime"]) // 1000,
                    "rate": float(v["fundingRate"]),
                    "mark": float(v["markPrice"]),
                }
                for v in r.json()
            ]
        )
        if g.empty:
            raise ValueError("Missing November funding " + sym)
        store_frame(g, path)
    return pd.read_parquet(path).set_index("ts").sort_index()


def reconcile(o, f, market):
    tapes, rates = market
    start = int(f["idx"][-1]) + 86340
    o["late_funding_unverified"] = 0
    coins = f.get("assets", PERPS)
    residual = o["q"][-1] + o["terminal_delta"]
    log = []
    for j, qty in enumerate(residual):
        left = abs(qty)
        side = "ask" if qty > 0 else "bid"
        direction = np.sign(qty)
        lot = f["lot"][j]
        if left < lot * 0.5:
            continue
        r = rates[j]
        for tick in tapes[j][tapes[j].side == side].itertuples():
            n = min(left, np.floor(float(tick.lots) / lot + 1e-8) * lot)
            if n < lot * 0.5:
                continue
            if r is None:
                r = nov_funding(coins[j])
                rates[j] = r
            cash = r[(r.index > start) & (r.index <= tick.ts)]
            unverified = r.empty
            reserve = 0.01 * n * tick.px if unverified else 0.0
            o["late_funding_unverified"] += int(unverified)
            funding = -direction * n * (cash.mark * cash.rate).sum()
            fee = n * tick.px * 0.0012
            slip = n * tick.px * 0.0005
            gain = direction * n * (tick.px - f["nxt"][-1, j]) + funding - fee
            o["net"][-1, j] += gain
            o["stress"][-1, j] += gain - slip - reserve
            o["fees"][-1, j] += fee
            o["funding"][-1, j] += funding
            log.append(
                {
                    "coin": coins[j],
                    "ts": tick.ts,
                    "change": -direction * n,
                    "price": tick.px,
                    "funding": funding,
                    "fees": fee,
                    "additional_net": gain,
                    "additional_stress": gain - slip - reserve,
                    "unverified_funding_reserve": reserve,
                }
            )
            left -= n
            if left < lot * 0.5:
                break
        residual[j] = direction * left
    o["timed_residual"] = o["residual"]
    o["residual"] = float(abs(residual).dot(f["nxt"][-1]))
    o["late_fills"] = log
    return o
