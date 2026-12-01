"""Download executable-side Kalshi Perps books and independent directional volume."""

import json
from pathlib import Path

import pandas as pd
from panel_data import store_frame

from data.kalshi_perps import get_perps, get_perps_pages

from .data import PERPS, ROOT, stamp


def collect(start="2026-07-01", end="2026-10-31"):
    meta = json.loads(Path("output/hedged-funding/universe.json").read_text())
    for t in [int(d.timestamp()) + 60 for d in pd.date_range(start, end, tz="UTC")] + [
        stamp(end) + 86340
    ]:
        path = ROOT / "kalshi" / f"{t}.parquet"
        if path.exists():
            continue
        raw = get_perps_pages("/trades", "trades", min_ts=t - 1, max_ts=t + 60)
        minutes = {}
        for r in raw:
            at = pd.Timestamp(r["created_time"]).timestamp()
            if t <= at < t + 60 and not r.get("is_block_trade"):
                minutes.setdefault(
                    (r.get("ticker", r.get("market_ticker")), r["taker_side"]), []
                ).append((float(r["price"]), int(float(r["count"]))))
        rows = []
        for c in PERPS:
            book = get_perps(
                f"/markets/KX{c}PERP/candlesticks",
                start_ts=t - 60,
                end_ts=t + 60,
                period_interval=1,
            )["candlesticks"]
            b = {int(v["end_period_ts"]): v for v in book}
            now = b.get(t, {})
            if not now:
                continue
            quote = [(now.get(k) or {}).get("close") for k in ("bid", "ask")]
            if any(v is None for v in quote):
                continue
            bid, ask = map(float, quote)
            if not 0 < bid <= ask:
                continue
            rec = {
                "ts": t,
                "coin": c,
                "mid": (bid + ask) / 2,
                "quoted_bid": bid,
                "quoted_ask": ask,
                "size": float(meta[c]["size"]),
            }
            for side, field, op, k in (("bid", "ask", max, "high"), ("ask", "bid", min, "low")):
                tr = minutes.get((f"KX{c}PERP", side), [])
                extreme = (b.get(t + 60, {}).get(field) or {}).get(k)
                rec[field] = (
                    op([float(extreme), ask if field == "ask" else bid] + [p for p, _ in tr])
                    if extreme is not None
                    else None
                )
                rec[field + "_lots"] = sum(n for _, n in tr) if extreme is not None else 0
            rows.append(rec)
        store_frame(pd.DataFrame(rows), path)
        print(t, len(rows), flush=True)
