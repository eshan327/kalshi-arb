"""Timestamp public range, threshold, spot and Perps prices and displayed capacity."""

import argparse
import json
import time
from pathlib import Path

import numpy as np
import pandas as pd
from hedged_funding import PRODUCTS
from panel_data import epoch, get
from panel_depth import sweep
from range_replication import event_terms, valid_terms

from core.config import API_BASE_URL, KALSHI_ENV
from data.kalshi_perps import get_perps
from data.kalshi_rest import _get_json, _public_pages


def snapshot(out, carry):
    if KALSHI_ENV != "prod":
        raise ValueError("Expected public production data")
    start = time.time()
    cl = (int(start) // 3600 + 1) * 3600
    data = {"started": start, "close": cl, "baskets": [], "perps_spot": []}
    for asset in ("BTC", "ETH"):
        rows = []
        for s in ("KX" + asset, "KX" + asset + "D"):
            ms = _public_pages(
                "/markets",
                "markets",
                {
                    "series_ticker": s,
                    "status": "open",
                    "min_close_ts": cl - 1,
                    "max_close_ts": cl + 1,
                },
            )
            for m in ms:
                if (
                    epoch(m["close_time"]) != cl
                    or not valid_terms(m, asset)
                    or m["strike_type"] != ("greater" if s.endswith("D") else "between")
                ):
                    continue
                rows.append(
                    {
                        "ticker": m["ticker"],
                        "kind": m["strike_type"],
                        "floor": m["floor_strike"],
                        "cap": m.get("cap_strike"),
                        "bid": float(m.get("yes_bid_dollars") or 0),
                        "ask": float(m.get("yes_ask_dollars") or 1),
                    }
                )
        if not rows:
            continue
        terms, groups = event_terms(pd.DataFrame(rows))
        usable = []
        for r, l, u in groups.itertuples(index=False, name=None):
            q = terms.loc[[r, l, u]]
            if not ((q.bid > 0) & (q.ask < 1) & (q.bid < q.ask)).all():
                continue
            # Deterministic sample of the tightest quoted baskets for price/size checking.
            prices = [1 - q.bid.iat[0], q.ask.iat[1], 1 - q.bid.iat[2]]
            usable.append((sum(prices), r, l, u, prices))
        for _, r, l, u, prices in sorted(usable)[:3]:
            legs = []
            for ticker, side, indicated in zip((r, l, u), ("no", "yes", "no"), prices, strict=True):
                now = time.time()
                levels = _get_json(f"{API_BASE_URL}/markets/{ticker}/orderbook")["orderbook_fp"]
                raw = levels[("yes" if side == "no" else "no") + "_dollars"]
                px = sweep({float(k) * 100: float(v) for k, v in raw})
                legs.append(
                    {
                        "ticker": ticker,
                        "side": side,
                        "start": now,
                        "received": time.time(),
                        "indicated": indicated,
                        "one_contract": float(px) if np.isfinite(px) else None,
                    }
                )
            data["baskets"].append(legs)
    for coin, m in json.loads((carry / "universe.json").read_text()).items():
        if not m["available"]:
            continue
        t = time.time()
        p = get_perps(f"/markets/{m['ticker']}/orderbook", depth=10)["orderbook"]
        r = get(f"{PRODUCTS}/{coin}-USD/book", params={"level": 1})
        r.raise_for_status()
        s = r.json()
        b = sorted((float(k), float(v)) for k, v in p["bids"])
        a = sorted((float(k), float(v)) for k, v in p["asks"])
        if not a or not b or not s["asks"] or not s["bids"]:
            continue
        sbid, sask = s["bids"][0], s["asks"][0]
        size = float(m["size"])
        data["perps_spot"].append(
            {
                "coin": coin,
                "start": t,
                "received": time.time(),
                "perp_bid": b[-1],
                "perp_ask": a[0],
                "spot_bid": list(map(float, sbid[:2])),
                "spot_ask": list(map(float, sask[:2])),
                "matched_one_lot": (
                    min(b[-1][1], a[0][1]) >= 1
                    and min(float(sbid[1]), float(sask[1])) >= size
                    and float(sbid[0]) * size >= float(m["spot_min"])
                    and float(m["minimum"]) <= 1
                ),
            }
        )
    data["finished"] = time.time()
    out.write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("out", type=Path)
    p.add_argument("--carry", type=Path, default=Path("output/hedged-funding"))
    a = p.parse_args()
    snapshot(a.out, a.carry)
