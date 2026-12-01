"""Observe the fixed four-anchor gold and hourly BTC/ETH signals on live public books."""

import argparse
import fcntl
import json
import logging
import math
import time
from pathlib import Path

import numpy as np
import pandas as pd
from hourly_archive import pair
from hourly_implied import signal
from metals_pricing import past_bases, prices
from panel_data import epoch
from panel_depth import sweep
from panel_forward import reconcile
from range_replication import valid_terms

from core.config import API_BASE_URL, KALSHI_ENV
from data.kalshi_perps import get_perps
from data.kalshi_rest import (
    _get_json,
    _public_pages,
    candle_close,
    get_batch_candlesticks,
    get_open_markets,
)
from research_signals import minute_variances, screen

logger = logging.getLogger(__name__)
START = int(pd.Timestamp("2026-11-27T05:30:00Z").timestamp())
END = START + 28 * 86400


def schedule():
    for close in range(START, END + 3601, 900):
        if close % 3600 == 0 and START <= close - 600 < END:
            yield close - 600, close, "hourly"
        if START <= close - 300 < END:
            yield close - 300, close, "gold"


def wait(ts):
    while time.time() < ts:
        time.sleep(min(30, max(0.01, ts - time.time())))


def prepare(coin, cl):
    assets = get_open_markets("KX" + coin + "15M")
    market = next(
        (
            m
            for m in assets
            if epoch(m["close_time"]) == cl
            and m.get("strike_type") == "greater_or_equal"
            and m.get("floor_strike") is not None
        ),
        None,
    )
    if not market:
        return None
    if coin == "GOLD":
        terms = _public_pages(
            "/markets",
            "markets",
            {
                "series_ticker": "KXGOLD15M",
                "status": "settled",
                "min_close_ts": cl - 7200,
                "max_close_ts": cl - 1,
                "limit": 200,
            },
        )
        size = float(get_perps("/markets/KXGOLDPERP")["market"]["contract_size"])
        return market, (terms, size)
    suffix = (
        pd.Timestamp(cl, unit="s", tz="UTC")
        .tz_convert("America/New_York")
        .strftime("%y%b%d%H")
        .upper()
    )
    series = f"KX{coin}D"
    res = _get_json(
        f"{API_BASE_URL}/events/{series}-{suffix}", params={"with_nested_markets": "true"}
    )
    ms = res["event"].get("markets") or res.get("markets") or []
    legs = pair(float(market["floor_strike"]), ms, cl)
    if len(legs) != 2 or not all(valid_terms(m, coin) for m in legs):
        return None
    return market, legs


def decide(coin, prepared, t):
    m, context = prepared
    k = float(m["floor_strike"])
    ids = [m["ticker"]] if coin == "GOLD" else [m["ticker"]] + [v["ticker"] for v in context]
    bars = get_batch_candlesticks(ids, t - 60, t)
    books = {}
    for key in ids:
        bar = next((item for item in bars[key] if item["end_period_ts"] == t), {})
        raw = [candle_close(bar, side) for side in ("yes_bid", "yes_ask")]
        if None in raw:
            return None
        books[key] = list(map(float, raw))
    b, a = books[ids[0]]
    if not 0 < b < a < 1:
        return {"signal": False, "reason": "invalid_digital_book", "books": books}
    common = {"ticker": ids[0], "strike": k, "books": books}
    if coin != "GOLD":
        legs = pd.DataFrame(context).set_index("ticker").rename(columns={"floor_strike": "floor"})
        bids = pd.Series({k: books[k][0] for k in legs.index})
        asks = pd.Series({k: books[k][1] for k in legs.index})
        sel = signal(k, b, a, legs, (bids, asks)).get("interpolate")
        return dict(
            **common,
            signal=sel is not None,
            **({"side": "yes" if sel[1] else "no", "cap": sel[2], "edge": sel[0]} if sel else {}),
        )
    terms, size = context
    raw = get_perps(
        "/markets/KXGOLDPERP/candlesticks", start_ts=t - 6000, end_ts=t, period_interval=1
    )["candlesticks"]
    mids = {}
    for bar in raw:
        lo = float((bar.get("bid") or {}).get("close") or 0)
        hi = float((bar.get("ask") or {}).get("close") or 0)
        if 0 < lo <= hi:
            mids[bar["end_period_ts"]] = (lo + hi) / (2 * size)
    anchors = {}
    for prev in terms:
        close = epoch(prev["close_time"])
        value = float(prev.get("expiration_value") or 0)
        if value > 0 and close in mids and prev.get("settlement_ts"):
            anchors[close] = epoch(prev["settlement_ts"]), math.log(mids[close] / value)
    basis = past_bases(anchors, t)
    var = minute_variances(mids, t)
    if not basis or not var or var[1] <= 0:
        return None
    forecast, _ = prices(mids[t], k - 0.005, var[1], basis)
    order = screen({"ask": a, "bid": b, "market_ticker": ids[0], "decision_ts": t}, forecast)
    return dict(
        **common,
        signal=bool(order),
        forecast=forecast,
        bases=basis,
        **({"side": order["side"], "cap": order["limit_price_cents"] / 100} if order else {}),
    )


def within_cap(levels, cap):
    usable = {float(p) * 100: float(n) for p, n in levels}
    px = sweep(usable, limit=cap)
    return float(px) if np.isfinite(px) else None


def cycle(path, t, cl, kind):
    with path.open("a", buffering=1) as fd:

        def save(event, **kw):
            fd.write(
                json.dumps(dict(received=time.time(), event=event, **kw), allow_nan=False) + "\n"
            )

        if path.stat().st_size == 0:
            save("registered", decision=t, close=cl, strategy=kind)
        wait(t - 25)
        prepared = {}
        for coin in ("GOLD",) if kind == "gold" else ("BTC", "ETH"):
            try:
                v = prepare(coin, cl)
                if v:
                    prepared[coin] = v
                else:
                    save("missing_terms", coin=coin)
            except (KeyError, ValueError, TypeError, OSError, RuntimeError) as exc:
                save("missing_terms", coin=coin, error=type(exc).__name__)
        wait(t + 1)
        orders = {}
        while prepared and time.time() < t + 35:
            for coin, v in list(prepared.items()):
                try:
                    result = decide(coin, v, t)
                except (KeyError, ValueError, TypeError, OSError, RuntimeError) as exc:
                    save("data_error", coin=coin, error=type(exc).__name__)
                    result = None
                if result is None:
                    continue
                if time.time() >= t + 40:
                    break
                save("decision", coin=coin, **result)
                del prepared[coin]
                if result["signal"]:
                    orders[result["ticker"]] = result
            if prepared:
                time.sleep(1)
        for c in prepared:
            save("missing_decision", coin=c)
        wait(t + 60)
        fills = 0
        for ticker, o in orders.items():
            started = time.time()
            if started > t + 65:
                save("missed_arrival", ticker=ticker)
                continue
            try:
                levels = _get_json(f"{API_BASE_URL}/markets/{ticker}/orderbook")["orderbook_fp"][
                    ("no" if o["side"] == "yes" else "yes") + "_dollars"
                ]
            except (KeyError, ValueError, TypeError, OSError, RuntimeError) as exc:
                save("book_error", ticker=ticker, error=type(exc).__name__)
                continue
            received = time.time()
            asks = [(1 - float(price), float(qty)) for price, qty in levels if float(qty) > 0]
            px = within_cap(levels, o["cap"]) if received <= t + 65 else None
            save(
                "paper_entry",
                ticker=ticker,
                side=o["side"],
                cap=o["cap"],
                requested=started,
                book_received=received,
                late=received > t + 65,
                best_offer=min((p for p, _ in asks), default=None),
                quantity_within_limit=sum(qty for price, qty in asks if price <= o["cap"] + 1e-9),
                price=px,
            )
            fills += int(px is not None)
        if not fills:
            save("complete", entries=0, net=0)


def run(root):
    if KALSHI_ENV != "prod":
        raise ValueError("Public production data required")
    root.mkdir(parents=True, exist_ok=True)
    with (root / "runner.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        pending = set(root.glob("*.jsonl"))

        def settle():
            for p in pending.copy():
                try:
                    if not reconcile(p):
                        pending.discard(p)
                except Exception:
                    logger.exception("Reconciliation deferred for %s", p)

        for t, cl, kind in schedule():
            if t <= time.time():
                continue
            dest = root / f"{t}-{kind}.jsonl"
            settle()
            if dest.exists():
                rows = dest.read_text().splitlines()
                if len(rows) != 1 or json.loads(rows[0])["event"] != "registered":
                    continue
            try:
                cycle(dest, t, cl, kind)
            except Exception:
                logger.exception("Interrupted cycle %s", dest)
            pending.add(dest)
        while pending:
            settle()
            if pending:
                time.sleep(30)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("directory", type=Path)
    run(p.parse_args().directory)
