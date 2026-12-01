"""Receipt-time order-flow, depth and reference-price markouts on a prediction capture."""

import argparse
import json
import math
from collections import Counter, defaultdict, deque
from pathlib import Path
from statistics import mean

from core.markets import get_market_profile, parse_iso8601_to_epoch
from data.capture import BookReplay, iter_capture
from research_signals import fee

PROD_WS = "wss://external-api-ws.kalshi.com/trade-api/ws/v2"


def sample_seconds(path, asset, endpoint=PROD_WS):
    """Sample known state at integer seconds, requiring fresh continuous two-sided depth."""
    profile = get_market_profile(asset)
    symbol = {"GOLD": "Metal.XAU/USD", "SILVER": "Metal.XAG/USD"}.get(profile.asset)
    replay = BookReplay()
    trades = defaultdict(deque)
    snapshots, closes = {}, {}
    grid = {}
    spot = spot_ts = 0
    last_trade_seq = {}
    flow_since = {}
    second = None
    events = Counter()
    for row in iter_capture(path, environment="prod", endpoint=endpoint):
        ns = row["received_ns"]
        now = ns / 1e9
        # Strictly before the incoming message. A long silence yields no fresh samples.
        end = (ns - 1) // 10**9
        if second is not None:
            for t in range(second, min(end + 1, second + 4)):
                for ticker, updated in replay.updated_ns.items():
                    if (
                        ticker not in snapshots
                        or t - updated / 1e9 > 2
                        or t >= closes.get(ticker, 0)
                    ):
                        continue
                    book = replay.books[ticker]
                    bid, ask, no_bid, _ = book.get_best_prices()
                    if bid is None or ask is None:
                        continue
                    buys = sum(q for p, q in book.yes.items() if p >= bid - 2)
                    sells = sum(q for p, q in book.no.items() if p >= no_bid - 2)
                    tape = trades[ticker]
                    while tape and tape[0][0] <= t - 5:
                        tape.popleft()
                    flow = sum(q for _, q in tape) if t - flow_since.get(ticker, t) >= 5 else 0
                    grid[ticker, t] = {
                        "segment": snapshots[ticker],
                        "bid": bid,
                        "ask": ask,
                        "bid_size": book.yes[bid],
                        "ask_size": book.no[no_bid],
                        "pressure": (buys - sells) / (buys + sells),
                        "flow": flow,
                        "spot": spot if 0 <= t - spot_ts <= 2 else None,
                    }
        second = end + 1
        data = row["data"]
        kind, msg = data.get("type"), data.get("msg", {})
        events[kind] += 1
        ticker = msg.get("market_ticker", "")
        if kind in {"session_start", "session_end"}:
            snapshots.clear()
            closes.clear()
            last_trade_seq.clear()
            flow_since.clear()
            trades.clear()
            spot = spot_ts = 0
        if kind == "market_metadata" and msg["ticker"].startswith(
            profile.kalshi_series_ticker + "-"
        ):
            closes[msg["ticker"]] = parse_iso8601_to_epoch(msg["close_time"])
        if (kind == "pyth_value" and symbol and msg.get("underlying_ticker") == symbol) or (
            kind == "cfbenchmarks_value_5hz" and msg.get("index_id") == profile.index_id
        ):
            source_ts = msg["source_ts_ms"] / 1000
            value = float(msg["value_usd"])
            if spot_ts < source_ts <= now + 0.25 and math.isfinite(value) and value > 0:
                spot, spot_ts = value, source_ts
        if kind == "trade" and ticker in closes and not msg.get("is_block_trade"):
            seq, sid = data.get("seq"), data.get("sid")
            last = last_trade_seq.get(sid)
            if type(seq) is int and (last is None or seq > last):
                if last is None or seq != last + 1:
                    trades[ticker].clear()
                    flow_since[ticker] = now
                last_trade_seq[sid] = seq
                side = msg.get("taker_outcome_side") or msg.get("taker_side")
                if side in {"yes", "no"}:
                    trades[ticker].append(
                        (now, float(msg["count_fp"]) * (1 if side == "yes" else -1))
                    )
        changed = replay.ingest(row)
        if kind == "orderbook_snapshot" and ticker in changed:
            snapshots[ticker] = ns
    return grid, events


def markouts(grid):
    buckets = defaultdict(list)
    for (ticker, t), current in grid.items():
        previous = grid.get((ticker, t - 5))
        entry = grid.get((ticker, t + 1))
        if not entry or entry["segment"] != current["segment"]:
            continue
        features = {k: current[k] for k in ("pressure", "flow")}
        if previous and previous["segment"] == current["segment"]:
            if previous["bid"] == current["bid"] and previous["ask"] == current["ask"]:
                features["pressure_change"] = current["pressure"] - previous["pressure"]
            if previous["pressure"] * current["pressure"] > 0:
                features["persistent_pressure"] = current["pressure"]
        if (
            previous
            and previous["segment"] == current["segment"]
            and previous["spot"]
            and current["spot"]
        ):
            features["reference"] = math.log(current["spot"] / previous["spot"])
        for horizon in (5, 15, 30):
            exit_quote = grid.get((ticker, t + 1 + horizon))
            if t % horizon or not exit_quote or exit_quote["segment"] != current["segment"]:
                continue
            for feature, value in features.items():
                if value == 0:
                    continue
                sign = 1 if value > 0 else -1
                if sign > 0:
                    buy, sell = entry["ask"], exit_quote["bid"]
                    qty = min(entry["ask_size"], exit_quote["bid_size"])
                else:
                    buy, sell = 100 - entry["bid"], 100 - exit_quote["ask"]
                    qty = min(entry["bid_size"], exit_quote["ask_size"])
                if qty < 1:
                    continue
                drift = (
                    sign * (exit_quote["ask"] + exit_quote["bid"] - entry["ask"] - entry["bid"]) / 2
                )
                net = sell - buy - 100 * (fee(buy / 100) + fee(sell / 100))
                buckets[feature, horizon].append((drift, net))
    return {
        f"{feature}_{h}s": {
            "n": len(rows),
            "mid_move_cents": mean(x for x, _ in rows),
            "net_round_trip_cents": mean(y for _, y in rows),
        }
        for (feature, h), rows in sorted(buckets.items())
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("asset")
    parser.add_argument("capture", type=Path)
    parser.add_argument("--endpoint", default=PROD_WS)
    args = parser.parse_args()
    grid, events = sample_seconds(args.capture, args.asset, args.endpoint)
    print(
        json.dumps(
            {
                "events": events,
                "markets": len({k for k, t in grid}),
                "sample_seconds": len(grid),
                "markouts": markouts(grid),
            },
            indent=2,
        )
    )
