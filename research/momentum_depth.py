"""Compare displayed marketable size with subsequent public volume for a frozen Perps basket."""

import argparse
import json
import math
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pandas as pd
from hedged_funding import PRODUCTS, iso
from panel_data import get
from perps_momentum import weights

from data.kalshi_perps import get_perps, get_perps_pages


def spot_close(coin, ts):
    r = get(
        f"{PRODUCTS}/{coin}-USD/candles",
        params={"start": iso(ts - 3600), "end": iso(ts), "granularity": 3600},
    )
    r.raise_for_status()
    return next((float(row[4]) for row in r.json() if row[0] == ts - 3600), None)


def sweep(levels, lots):
    left = lots
    cost = 0.0
    for price, count in levels:
        fill = min(left, int(count))
        cost += fill * price
        left -= fill
        if not left:
            break
    return {"lots": lots - left, "vwap": cost / (lots - left) if left < lots else None}


def record(out, carry, scheduled):
    univ = json.loads((carry / "universe.json").read_text())
    now = datetime.now(UTC)
    anchor = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if scheduled:
        anchor += timedelta(days=(-now.weekday()) % 7)
        if now > anchor + timedelta(minutes=55):
            anchor += timedelta(days=7)
    t = int(anchor.timestamp())
    arrival = t + 3600

    def wait_until(ts):
        while time.time() < ts:
            time.sleep(min(30, max(0.01, ts - time.time())))

    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("x", buffering=1) as file:

        def save(event, **kw):
            file.write(
                json.dumps({"received": time.time(), "event": event, **kw}) + "\n"
            )

        save(
            "registered",
            decision=t,
            scheduled=scheduled,
            lookback=28,
            nominal_leg_usd=100,
        )
        if scheduled:
            wait_until(t + 3)

        def reference(c):
            if not univ[c]["available"] or float(univ[c]["minimum"]) > 1:
                return c, None
            past = spot_close(c, t - 28 * 86400)
            cur = spot_close(c, t)
            if not past or not cur:
                return c, None
            tape = get_perps(
                f"/markets/{univ[c]['ticker']}/candlesticks",
                start_ts=t - 3600,
                end_ts=t,
                period_interval=60,
            )["candlesticks"]
            bar = next((x for x in tape if x["end_period_ts"] == t), {})
            b = float((bar.get("bid") or {}).get("close") or 0)
            a = float((bar.get("ask") or {}).get("close") or 0)
            mid = (a + b) / 2
            return c, (
                [cur / past - 1, mid] if 0 < b <= a and (a - b) / mid <= 0.01 else None
            )

        with ThreadPoolExecutor(3) as pool:
            inputs = {
                c: v for c, v in pool.map(reference, sorted(univ)) if v is not None
            }
        w = weights(pd.Series({c: v[0] for c, v in inputs.items()}), "relative")
        targets = {
            c: int(v / inputs[c][1]) for c, v in w.items() if int(v / inputs[c][1])
        }
        save(
            "targets",
            eligible=len(inputs),
            gross_target=400,
            returns_and_mids=inputs,
            lots=targets,
        )
        if scheduled:
            wait_until(arrival)
            if time.time() - arrival > 5:
                save("missed_execution")
                return
        first_clock = arrival if scheduled else time.time()
        receipts = {}
        for coin, delta in targets.items():
            start = time.time()
            b = get_perps(f"/markets/{univ[coin]['ticker']}/orderbook", depth=100)[
                "orderbook"
            ]
            asks = delta > 0
            levels = sorted(
                ((float(p), float(n)) for p, n in b["asks" if asks else "bids"]),
                reverse=not asks,
            )
            seen = time.time()
            fill = sweep(levels, abs(delta))
            receipts[coin] = (first_clock if scheduled else seen, delta)
            save(
                "book",
                coin=coin,
                requested=start,
                observed=seen,
                lots=delta,
                top=levels[0] if levels else None,
                fill=fill,
            )
        if receipts:
            wait_until(max(t0 for t0, _ in receipts.values()) + 63)
        gated = {}
        for coin, (ts, delta) in receipts.items():
            raw = get_perps_pages(
                "/trades",
                "trades",
                ticker=univ[coin]["ticker"],
                min_ts=math.floor(ts) - 1,
                max_ts=math.ceil(ts + 60),
            )
            hits = sorted(
                (
                    pd.Timestamp(r["created_time"]).timestamp(),
                    r["trade_id"],
                    float(r["price"]),
                    float(r["count"]),
                )
                for r in raw
                if not r.get("is_block_trade")
                and r["taker_side"] == ("bid" if delta > 0 else "ask")
                and ts <= pd.Timestamp(r["created_time"]).timestamp() < ts + 60
            )
            fill = sweep([(px, n) for _, _, px, n in hits], abs(delta))
            save("trade_window", coin=coin, lots=delta, fill=fill)
            if fill["lots"]:
                gated[coin] = (1 if delta > 0 else -1) * fill["lots"]
        wait_until(first_clock + 120)
        for coin, delta in gated.items():
            requested = time.time()
            if requested > first_clock + 125:
                save("missed_gated_execution", coin=coin, lots=delta)
                continue
            book = get_perps(f"/markets/{univ[coin]['ticker']}/orderbook", depth=100)[
                "orderbook"
            ]
            levels = sorted(
                (
                    (float(p), float(n))
                    for p, n in book["asks" if delta > 0 else "bids"]
                ),
                reverse=delta < 0,
            )
            save(
                "gated_book",
                coin=coin,
                requested=requested,
                lots=delta,
                fill=sweep(levels, abs(delta)),
            )

        save("complete")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("receipt", type=Path)
    p.add_argument("--carry", type=Path, default=Path("output/hedged-funding"))
    p.add_argument("--next-monday", action="store_true")
    a = p.parse_args()
    record(a.receipt, a.carry, a.next_monday)
