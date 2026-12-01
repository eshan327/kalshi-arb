"""Observe the next 15-minute decision with a frozen model and public REST data."""

import argparse
import json
import math
import time
from pathlib import Path
from statistics import mean

from core.config import API_BASE_URL, KALSHI_ENV
from core.markets import get_market_profile, parse_iso8601_to_epoch
from data.kalshi_perps import get_perps
from data.kalshi_rest import _get_json, get_market_candlesticks, get_open_markets
from research_signals import feature_row, perp_forecast, probability, quote, screen


def observe(model):
    if KALSHI_ENV != "prod":
        raise ValueError("Public research inputs require KALSHI_ENV=prod")
    profile = get_market_profile(model["asset"])
    now = time.time()
    # Five minutes before the next quarter-hour close. Wait for the completed bar.
    decision = math.ceil((now - 1 + 300) / 900) * 900 - 300
    trained_before = parse_iso8601_to_epoch(model["trained_before"])
    if trained_before is None or trained_before > decision:
        raise ValueError("Model training must precede the observation")
    offsets = {(b, h): v for b, h, v in model["offsets"]}
    time.sleep(max(0, decision + 1 - time.time()))
    markets = get_open_markets(profile.kalshi_series_ticker)
    market = next(
        (
            m
            for m in markets
            if parse_iso8601_to_epoch(m["close_time"]) == decision + 300
            and parse_iso8601_to_epoch(m["open_time"]) == decision - 600
        ),
        None,
    )
    log = {
        "asset": profile.asset,
        "bar_end_ts": decision,
        "trained_before": model["trained_before"],
    }
    if market is None:
        return {**log, "status": "market_unavailable"}
    ticker = market["ticker"]
    log["market_ticker"] = ticker
    perp = "KX" + profile.asset + "PERP"
    while time.time() < decision + 30:
        candles = get_market_candlesticks(
            profile.kalshi_series_ticker,
            ticker,
            start_ts=decision - 60,
            end_ts=decision,
            archived=False,
        )
        pair = next((quote(r, True) for r in candles if r["end_period_ts"] == decision), None)
        page = get_perps(
            f"/markets/{perp}/candlesticks",
            start_ts=decision - 3660,
            end_ts=decision,
            period_interval=1,
        )
        if page.get("ticker") != perp:
            raise ValueError("Unexpected Perps market")
        mids = {r["end_period_ts"]: mean(q) for r in page["candlesticks"] if (q := quote(r, False))}
        forecast = perp_forecast(mids, decision - 600, decision, 5)
        observed = time.time()
        if pair and forecast is not None and observed < decision + 30:
            row = feature_row(ticker, decision, pair, forecast)
            p = probability(row, offsets, model["slope"])
            signal = screen(row, p)
            log.update(
                decision_ts=observed,
                model_probability=p,
                market_mid=row["mid"],
                bid=pair[0],
                ask=pair[1],
                perp_probability=forecast,
            )
            if signal is None:
                return {**log, "status": "no_signal"}
            signal["decision_ts"] = observed
            time.sleep(0.1)
            book = _get_json(f"{API_BASE_URL}/markets/{ticker}/orderbook")["orderbook_fp"]
            opposing = "no_dollars" if signal["side"] == "yes" else "yes_dollars"
            levels = sorted((float(price), float(qty)) for price, qty in (book.get(opposing) or []))
            best, qty = levels[-1] if levels else (0, 0)
            ask_cents = round(100 * (1 - best), 4)
            return {
                **log,
                "status": "signal",
                "signal": signal,
                "book_received_ts": time.time(),
                "best_ask_cents": ask_cents if levels else None,
                "displayed_size": qty,
                "one_contract_marketable": qty >= 1 and ask_cents <= signal["limit_price_cents"],
            }
        time.sleep(1)
    return {**log, "status": "inputs_unavailable_within_30s"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    args = parser.parse_args()
    print(json.dumps(observe(json.loads(args.model.read_text())), indent=2))
