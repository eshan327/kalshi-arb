"""Check one-contract CSV signals against Kalshi Eye BBO and incident Parquet files."""

import argparse
import json
from collections import Counter
from datetime import UTC, date, datetime, time
from decimal import ROUND_CEILING, Decimal
from pathlib import Path

import duckdb

from core.markets import parse_iso8601_to_epoch
from taker_backtest import TAKER_COEFFICIENT, load_signals


# Inputs are one UTC archive day. Discard the whole hour when the recorder reports an incident.
def replay(history, signals, bbo, incidents, day, latency):
    start = datetime.combine(date.fromisoformat(day), time.min, UTC).timestamp()
    markets = {m["ticker"]: m for m in json.loads((history / "source.json").read_text())["markets"]}
    orders = [
        r for r in load_signals(signals, markets) if start <= r["decision_ts"] < start + 86400
    ]
    if any(r["contracts"] != 1 for r in orders):
        raise ValueError("This archive study prices one contract per market")
    con = duckdb.connect()
    try:
        con.execute("create table orders(ticker varchar, arrival double, side varchar, lim double)")
        if orders:
            con.executemany(
                "insert into orders values (?, ?, ?, ?)",
                [
                    (
                        r["market_ticker"],
                        float(r["decision_ts"]) + latency,
                        r["side"],
                        float(r["limit_price_cents"]) / 100,
                    )
                    for r in orders
                ],
            )
        rows = con.execute(
            """
            select o.*, epoch(b.ts_recv), b.yes_bid, b.yes_ask, b.yes_bid_size, b.yes_ask_size,
                   exists(select 1 from read_parquet(?) i where epoch(i.hour_start)=floor(arrival/3600)*3600)
            from orders o asof left join (
                select * from read_parquet(?, file_row_number=true)
                qualify row_number() over(partition by ticker,ts_recv order by file_row_number desc)=1
            ) b
            on o.ticker=b.ticker and o.arrival>=epoch(b.ts_recv)
            order by arrival
        """,
            [str(incidents), str(bbo)],
        ).fetchall()
    finally:
        con.close()

    counts = Counter()
    pnl = Decimal(0)
    for ticker, arrival, side, limit, received, bid, ask, bs, az, outage in rows:
        if arrival >= parse_iso8601_to_epoch(markets[ticker]["close_time"]):
            counts["closed"] += 1
        elif outage:
            counts["incident_hour"] += 1
        elif (
            received is None
            or arrival - received > 2
            or bid is None
            or ask is None
            or not 0 < bid < ask < 1
        ):
            counts["missing_or_stale"] += 1
        else:
            if side not in {"yes", "no"}:
                raise ValueError("Invalid signal side")
            price = Decimal(str(ask)) if side == "yes" else 1 - Decimal(str(bid))
            if price > Decimal(str(limit)):
                counts["outside_limit"] += 1
            elif (az if side == "yes" else bs) is None or (az if side == "yes" else bs) < 1:
                counts["insufficient_size"] += 1
            else:
                fee = (TAKER_COEFFICIENT * price * (1 - price)).quantize(
                    Decimal("0.01"), rounding=ROUND_CEILING
                )
                pnl += int(markets[ticker]["result"] == side) - price - fee
                counts["filled_estimate"] += 1
    return {
        "day": day,
        "latency_seconds": latency,
        "signals": len(rows),
        "statuses": counts,
        "net_dollars": float(pnl),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("history", "signals", "bbo", "incidents"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--day", required=True)
    args = parser.parse_args()
    print(json.dumps([replay(**vars(args), latency=t) for t in (0.1, 1, 5, 60)], indent=2))
