"""Price two-sided event exposures ahead of scheduled FOMC statements."""

import json

import numpy as np
import pandas as pd
from hedged_funding import PRODUCTS, iso
from hedged_funding import get as spot_get
from hourly_archive import candle
from panel_data import epoch
from panel_search import fees
from range_replication import TradeTape, valid_terms

from data.kalshi_rest import (
    _public_pages,
    get_historical_cutoff,
    get_market_candlesticks,
)

from .data import ROOT

MEETINGS = [
    "2025-01-29",
    "2025-03-19",
    "2025-05-07",
    "2025-06-18",
    "2025-07-30",
    "2025-09-17",
    "2025-10-29",
    "2025-12-10",
    "2026-01-28",
    "2026-03-18",
    "2026-04-29",
    "2026-06-17",
    "2026-07-29",
    "2026-09-16",
    "2026-10-28",
]


def run(after=False):
    prefix = "event-post" if after else "event"
    clock = "14:05" if after else "13:55"
    tape = TradeTape(ROOT / "events")
    cutoff = epoch(get_historical_cutoff()["market_settled_ts"])
    rows = []
    qa = []
    for meeting in MEETINGS:
        for kind, lag in (("event", 0), ("control", 7)):
            dt = pd.Timestamp(meeting + " " + clock, tz="America/New_York") - pd.Timedelta(days=lag)
            t = int(dt.timestamp())
            cl = int(dt.replace(hour=15, minute=0).timestamp())
            suffix = dt.strftime("%y%b%d").upper() + "15"
            for c in ("BTC", "ETH"):
                series = f"KX{c}D"
                path = ROOT / "events" / f"{c}-{t}.json"
                if path.exists():
                    entry = json.loads(path.read_text())
                else:
                    terms = _public_pages(
                        "/historical/markets" if cl < cutoff else "/markets",
                        "markets",
                        {"event_ticker": series + "-" + suffix, "limit": 1000},
                    )
                    terms = [
                        v
                        for v in terms
                        if v.get("strike_type") == "greater"
                        and v.get("floor_strike") is not None
                        and epoch(v["close_time"]) == cl
                        and valid_terms(v, c)
                        and v.get("result") in ("yes", "no")
                    ]
                    r = spot_get(
                        f"{PRODUCTS}/{c}-USD/candles",
                        params={"start": iso(t - 60), "end": iso(t), "granularity": 60},
                    )
                    r.raise_for_status()
                    price = next((float(a[4]) for a in r.json() if a[0] == t - 60), None)
                    entry = {"listed": len(terms), "reference": price, "wings": {}}
                    books = {}
                    for width in (0.005, 0.01):
                        if not price:
                            continue
                        lower = [
                            v for v in terms if float(v["floor_strike"]) <= price * (1 - width)
                        ]
                        upper = [
                            v for v in terms if float(v["floor_strike"]) >= price * (1 + width)
                        ]
                        if not lower or not upper:
                            continue
                        selected = [
                            max(lower, key=lambda a: float(a["floor_strike"])),
                            min(upper, key=lambda a: float(a["floor_strike"])),
                        ]
                        for v in selected:
                            key = v["ticker"]
                            if key in books:
                                continue
                            bars = get_market_candlesticks(
                                series,
                                key,
                                start_ts=t - 60,
                                end_ts=t + 60,
                                archived=epoch(v["settlement_ts"]) < cutoff,
                            )
                            p, a = candle(bars, t)
                            ep, ea = candle(bars, t + 60)

                            def clean(x):
                                return float(x) if np.isfinite(x) else None

                            books[key] = {
                                "ticker": key,
                                "payout": int(v["result"] == "yes"),
                                "strike": v["floor_strike"],
                                "bid": clean(p),
                                "ask": clean(a),
                                "late_bid": clean(ep),
                                "late_ask": clean(ea),
                            }
                        entry["wings"][str(width)] = [books[v["ticker"]] for v in selected]
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(json.dumps(entry))
                qa.append(
                    {
                        "meeting": meeting,
                        "kind": kind,
                        "coin": c,
                        "listed": entry["listed"],
                        "brackets": len(entry["wings"]),
                    }
                )
                for w, legs in entry["wings"].items():
                    if not all(
                        v["bid"] is not None
                        and v["ask"] is not None
                        and 0 < v["bid"] < v["ask"] < 1
                        and v["ask"] - v["bid"] <= 0.05000001
                        for v in legs
                    ):
                        continue
                    for mode, sides in (("outside", ("no", "yes")), ("inside", ("yes", "no"))):
                        for v, side in zip(legs, sides, strict=True):
                            yes = side == "yes"
                            cap = v["ask"] if yes else 1 - v["bid"]
                            trade = tape.price(v["ticker"], t + 60, side)
                            offer = (
                                (v["late_ask"] if yes else 1 - v["late_bid"])
                                if v["late_bid"] is not None
                                and v["late_ask"] is not None
                                and 0 <= v["late_bid"] < v["late_ask"] <= 1
                                else np.nan
                            )
                            px = max(offer, trade) if np.isfinite([offer, trade]).all() else np.nan
                            fill = 0 < px <= cap + 1e-8
                            net = (float(v["payout"] == yes) - px - fees(px)) if fill else 0.0
                            rows.append(
                                {
                                    "meeting": meeting,
                                    "kind": kind,
                                    "coin": c,
                                    "mode": mode,
                                    "width": float(w),
                                    "ticker": v["ticker"],
                                    "side": side,
                                    "cap": cap,
                                    "price": px if fill else np.nan,
                                    "net": net,
                                    "stress": net - 0.01 * fill,
                                }
                            )
    f = pd.DataFrame(
        rows,
        columns=[
            "meeting",
            "kind",
            "coin",
            "mode",
            "width",
            "ticker",
            "side",
            "cap",
            "price",
            "net",
            "stress",
        ],
    )
    q = pd.DataFrame(qa)
    f.to_csv(ROOT / f"{prefix}-orders.csv", index=False)
    q.to_csv(ROOT / f"{prefix}-coverage.csv", index=False)
    out = []
    for period, kept in (("diagnostic", MEETINGS[:11]), ("transfer", MEETINGS[11:])):
        for kind in ("event", "control"):
            dates = q[q.meeting.isin(kept) & (q.kind == kind)]
            for w in (0.005, 0.01):
                for mode in ("inside", "outside"):
                    g = f[
                        f.meeting.isin(kept)
                        & (f.kind == kind)
                        & (f.width == w)
                        & (f["mode"] == mode)
                    ]
                    counts = g.groupby(["meeting", "coin"]).price.count()
                    out.append(
                        {
                            "period": period,
                            "kind": kind,
                            "mode": mode,
                            "width": w,
                            "scheduled": len(dates),
                            "listed": int((dates.listed > 0).sum()),
                            "two_sided_baskets": len(counts),
                            "fills": int(g.price.notna().sum()),
                            "complete": int((counts == 2).sum()),
                            "partial": int((counts == 1).sum()),
                            "net": g.net.sum(),
                            "stress": g.stress.sum(),
                        }
                    )
    (ROOT / f"{prefix}-results.json").write_text(json.dumps(out, indent=2) + "\n")
