"""Full-day BTC depth, flow, spot and passive queue checks on the Kalshi Eye sample."""

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean

import duckdb

from core.markets import parse_iso8601_to_epoch
from research_markouts import markouts
from research_signals import fee


def analyze(prefix, history):
    con = duckdb.connect()

    def parquet(name):
        return str(prefix.parent / (prefix.name + "-" + name + ".parquet"))

    sources = json.loads((history / "source.json").read_text())["markets"]
    times = {
        m["ticker"]: (
            parse_iso8601_to_epoch(m["open_time"]),
            parse_iso8601_to_epoch(m["close_time"]),
        )
        for m in sources
    }
    # Credit a print to the first whole second by which both timestamps have passed.
    trades = defaultdict(Counter)
    for ticker, t, side, price, size in con.execute(
        """
        select ticker, ceil(greatest(epoch(ts_recv), epoch(ts_venue)))::bigint, taker_side,
               yes_price, sum(size::decimal(18,2))::double from read_parquet(?) group by all
    """,
        [parquet("trades")],
    ).fetchall():
        trades[ticker, t][side, round(100 * price, 4)] += size
    signed = {
        k: sum(q if side == "yes" else -q for (side, _), q in v.items()) for k, v in trades.items()
    }
    # A snapshot can be carried forward by the data vendor. Require an independently
    # timestamped recent BBO and use that BBO for every execution price and size.
    depth = []
    for side in ("bid", "ask"):
        depth.append(
            " + ".join(
                f"case when abs(s.{side}_px_{i}-s.{side}_px_0)<=0.020000001 "
                f"then coalesce(s.{side}_sz_{i},0) else 0 end"
                for i in range(10)
            )
        )
    records = con.execute(
        f"""
        with snapshots as (
            select s.ts, s.ticker, ({depth[0]}) as buys, ({depth[1]}) as sells
            from read_parquet(?) s where not exists(
                select 1 from read_parquet(?) i where date_trunc('hour',s.ts)=i.hour_start)
        ), books as (
            select s.*, b.yes_bid, b.yes_ask, b.yes_bid_size, b.yes_ask_size,
                   epoch(s.ts)-epoch(b.ts_recv) as book_age
            from snapshots s asof left join (
                select * from read_parquet(?, file_row_number=true)
                qualify row_number() over(partition by ticker,ts_recv order by file_row_number desc)=1
            ) b
            on s.ticker=b.ticker and s.ts>=b.ts_recv
        ), spot as (
            select ts_recv, mid from read_parquet(?, file_row_number=true) where source='kraken' and mid>0
            qualify row_number() over(partition by ts_recv order by file_row_number desc)=1
        )
        select b.ticker, epoch(b.ts)::bigint, buys, sells, yes_bid, yes_ask, yes_bid_size, yes_ask_size,
               case when epoch(b.ts)-epoch(p.ts_recv)<=2 then p.mid end
        from books b asof left join spot p on b.ts>=p.ts_recv
        where book_age<=2 and yes_bid>0 and yes_ask<1 and yes_bid<yes_ask and buys+sells>0
        order by b.ticker,b.ts
    """,
        [parquet("book_snap_1s"), parquet("incidents"), parquet("bbo"), parquet("spot")],
    ).fetchall()
    con.close()
    grid = {}
    previous = None
    segment = 0
    for ticker, t, buys, sells, bid, ask, bs, az, spot in records:
        if ticker not in times or not times[ticker][0] <= t < times[ticker][1]:
            continue
        if previous != (ticker, t - 1):
            segment += 1
        previous = ticker, t
        grid[ticker, t] = {
            "bid": round(100 * bid, 4),
            "ask": round(100 * ask, 4),
            "bid_size": bs,
            "ask_size": az,
            "pressure": (buys - sells) / (buys + sells),
            "flow": round(sum(signed.get((ticker, t - i), 0) for i in range(5)), 2),
            "spot": spot,
            "segment": segment,
        }
    return {
        "markets": len({ticker for ticker, _ in grid}),
        "seconds": len(grid),
        "markouts": markouts(grid),
        "passive_pressure_15s": passive(grid, trades),
    }


def passive(grid, trades):
    """Join the inside queue on the pressure side for 5s, cross out after 15s."""
    pnl = []
    attempts = 0
    for (ticker, t), row in grid.items():
        if t % 15 or row["pressure"] == 0:
            continue
        entry, exit_quote = grid.get((ticker, t + 1)), grid.get((ticker, t + 16))
        if not entry or not exit_quote or row["segment"] != exit_quote["segment"]:
            continue
        yes = row["pressure"] > 0
        price = entry["bid"] if yes else entry["ask"]
        head = entry["bid_size" if yes else "ask_size"]
        if exit_quote["bid_size" if yes else "ask_size"] < 1:
            continue
        attempts += 1
        # Exact-price prints only. Ignore all cancellations ahead and trade-throughs.
        key = ("no" if yes else "yes", price)
        consumed = sum(trades.get((ticker, s), {}).get(key, 0) for s in range(t + 2, t + 7))
        if consumed < head + 1:
            continue
        entry_price = price if yes else 100 - price
        sale = exit_quote["bid"] if yes else 100 - exit_quote["ask"]
        pnl.append(sale - entry_price - 100 * fee(sale / 100))  # zero maker fee assumption
    return {
        "attempts": attempts,
        "queue_fill_estimates": len(pnl),
        "net_cents_per_fill": mean(pnl) if pnl else None,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prefix", type=Path, help="Prefix before -bbo.parquet, -spot.parquet, etc.")
    parser.add_argument("history", type=Path)
    args = parser.parse_args()
    print(json.dumps(analyze(args.prefix, args.history), indent=2))
