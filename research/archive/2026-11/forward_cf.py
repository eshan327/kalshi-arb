"""Log one live CF decision and its one-minute delayed book/settlement using GETs."""

import argparse
import asyncio
import json
import math
import time
from contextlib import suppress
from pathlib import Path

from core.config import KALSHI_ENV
from core.markets import (
    extract_settlement_decimals,
    extract_suggested_strike,
    get_market_profile,
    parse_iso8601_to_epoch,
)
from data.kalshi_rest import _signed_get
from data.streamer import get_live_market_info, run_market_streamer
from pricing.live_pricing import compute_live_pricing_snapshot
from research_signals import feature_row, fee, quote, screen


async def until(ts):
    await asyncio.sleep(max(0, ts - time.time()))


async def observe(asset, output, capture):
    if KALSHI_ENV != "prod":
        raise ValueError("The study requires production market data")
    profile = get_market_profile(asset)
    if not profile.index_id:
        raise ValueError("A CF-settled crypto contract is required")
    # Allow the full five-minute realized-volatility input to warm up.
    target = math.ceil((time.time() + 300 + 300) / 900) * 900 - 300
    stream = asyncio.create_task(run_market_streamer(str(capture) if capture else None, profile))
    with output.open("x", buffering=1) as log:

        def record(**fields):
            log.write(json.dumps(dict(asset=asset, bar_end_ts=target, **fields)) + "\n")

        try:
            await until(target + 0.4)
            now = time.time()
            m = get_live_market_info()
            ticker = m.get("ticker")
            if parse_iso8601_to_epoch(m.get("close_time")) != target + 300 or now > target + 2:
                record(status="missed_market_or_deadline", received_ts=now)
                return
            snap = compute_live_pricing_snapshot(
                profile=profile,
                strike=extract_suggested_strike(m),
                market_ticker=ticker,
                close_time_iso=m["close_time"],
                settlement_decimals=extract_settlement_decimals(
                    m, profile.settlement_decimals_fallback
                ),
            )
            if not snap.get("ready"):
                record(
                    status="missing_model_inputs",
                    ticker=ticker,
                    received_ts=now,
                    reason=snap.get("reason"),
                )
                return
            p = snap["p_model"]
            await until(target + 1)
            pair = None
            while time.time() < target + 20:
                page = await asyncio.to_thread(
                    _signed_get,
                    f"/series/{profile.kalshi_series_ticker}/markets/{ticker}/candlesticks",
                    {"start_ts": target - 60, "end_ts": target, "period_interval": 1},
                )
                if page.get("ticker") != ticker:
                    raise ValueError("Returned candle ticker mismatch")
                pair = next(
                    (quote(r, True) for r in page["candlesticks"] if r["end_period_ts"] == target),
                    None,
                )
                if pair:
                    break
                await asyncio.sleep(0.5)
            decision = time.time()
            if not pair or decision > target + 20:
                record(status="late_or_missing_bar", ticker=ticker, received_ts=decision)
                return
            signal = screen(feature_row(ticker, target, pair, p), p)
            if signal:
                signal["decision_ts"] = decision
            record(
                status="signal" if signal else "no_signal",
                ticker=ticker,
                model_ts=now,
                decision_ts=decision,
                probability=p,
                bid=pair[0],
                ask=pair[1],
                signal=signal,
            )
            entry = None
            if signal:
                await until(target + 60)
                sent = time.time()
                book = await asyncio.to_thread(_signed_get, f"/markets/{ticker}/orderbook", {})
                received = time.time()
                opposing = "no_dollars" if signal["side"] == "yes" else "yes_dollars"
                levels = [
                    (float(price), float(qty))
                    for price, qty in (book["orderbook_fp"].get(opposing) or [])
                    if float(qty) > 0
                ]
                price, size = max(levels, default=(0.0, 0.0))
                ask = round(1 - price, 6) if levels else None
                if (
                    received <= target + 62
                    and size >= 1
                    and ask is not None
                    and ask * 100 <= signal["limit_price_cents"] + 1e-8
                ):
                    entry = ask
                record(
                    status="book_check",
                    ticker=ticker,
                    requested_ts=sent,
                    received_ts=received,
                    displayed_ask=ask,
                    displayed_size=size,
                    simulated_entry=entry,
                )
        finally:
            stream.cancel()
            with suppress(asyncio.CancelledError):
                await stream
        await until(target + 307)
        for _ in range(30):
            market = (await asyncio.to_thread(_signed_get, f"/markets/{ticker}", {}))["market"]
            if (
                market["ticker"] == ticker
                and market.get("result") in {"yes", "no"}
                and market.get("settlement_ts")
            ):
                pnl = (
                    int(signal["side"] == market["result"]) - entry - fee(entry)
                    if entry is not None
                    else 0.0
                )
                record(
                    status="settlement",
                    ticker=ticker,
                    result=market["result"],
                    settlement_ts=market["settlement_ts"],
                    contracts=int(entry is not None),
                    fee_reserve=fee(entry) if entry is not None else 0.0,
                    paper_net=pnl,
                )
                return
            await asyncio.sleep(4)
        record(status="settlement_pending", ticker=ticker)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("asset")
    parser.add_argument("output", type=Path)
    parser.add_argument("--capture", type=Path)
    args = parser.parse_args()
    asyncio.run(observe(args.asset, args.output, args.capture))
