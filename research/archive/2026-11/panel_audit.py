"""Audit time coverage, mirror integrity and sampled official quotes for the research panel."""

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd
from panel_data import epoch

from data.kalshi_rest import (
    get_historical_cutoff,
    get_market_candlesticks,
    get_market_trades,
)


def counts(con, path, sql):
    return con.execute(sql, [str(path)]).df().to_dict("records")


def check_trades(root, cutoff):
    total = matches = trades = 0
    deviations = []
    for day in ("2025-12-23", "2026-02-19", "2026-06-17", "2026-08-17", "2026-10-05", "2026-11-19"):
        bars = pd.read_parquet(root / "flow" / (day + ".parquet"))
        for coin in ("BTC", "HYPE", "DOGE", "COPPER"):
            candidates = bars[
                bars.ticker.str.startswith("KX" + coin + "15M-") & bars.prints.between(5, 150)
            ]
            if candidates.empty:
                continue
            row = candidates.iloc[len(candidates) // 2]
            end = int(row.end_period_ts)
            samples = get_market_trades(
                ticker=row.ticker, min_ts=end - 60, max_ts=end, cutoff_ts=cutoff
            )
            samples = [
                s for s in samples if end - 60 <= pd.Timestamp(s["created_time"]).timestamp() < end
            ]
            total += 1
            trades += len(samples)
            qty = np.array([float(s["count_fp"]) for s in samples])
            px = np.array([float(s["yes_price_dollars"]) for s in samples])
            signed = sum(float(s["count_fp"]) for s in samples if s["taker_side"] == "yes")
            same = (
                len(samples) == row.prints
                and np.isclose(qty.sum(), row.quantity)
                and np.isclose(signed, row.yes_qty)
                and len(qty) > 0
                and np.isclose(np.average(px, weights=qty), row.trade_vwap)
            )
            if same:
                matches += 1
            else:
                deviations.append(
                    {
                        "ticker": row.ticker,
                        "end": end,
                        "exchange": len(samples),
                        "archive": int(row.prints),
                    }
                )
    return {
        "minutes": total,
        "matching": matches,
        "exchange_prints": trades,
        "differences": deviations,
    }


def audit(root):
    with duckdb.connect(config={"threads": 3}) as c:
        terms = counts(
            c,
            root / "terms/*.parquet",
            """select count(*) as markets,min(open_ts) as first_open,
            max(close_ts) as latest_close from read_parquet(?,union_by_name=true)""",
        )[0]
        flow = counts(
            c,
            root / "flow/*.parquet",
            """select count(*) as active_minutes,sum(prints)::bigint as public_prints,
            sum(quantity) as contracts,count(distinct ticker) as markets,min(end_period_ts) as first_bar,
            max(end_period_ts) as last_bar from read_parquet(?)""",
        )[0]
        quote = (
            c.execute(
                """
            with allbars as (
             select ticker,end_period_ts from read_parquet(?) union all
             select ticker,end_period_ts from read_parquet(?)
            ) select count(*) as distinct_bars,count(distinct ticker) as markets,min(end_period_ts) as first_bar,
               max(end_period_ts) as last_bar from (select distinct ticker,end_period_ts from allbars)
        """,
                [str(root / "mirror/quote_history/*.parquet"), str(root / "official/*.parquet")],
            )
            .df()
            .to_dict("records")[0]
        )
        overlap = (
            c.execute(
                """select count(*) as matched,
          count(*) filter(where a.yes_bid is distinct from b.yes_bid or a.yes_ask is distinct from b.yes_ask) as quote_mismatches,
          count(*) filter(where a.result is distinct from b.result) as settlement_mismatches,
          count(*) filter(where a.volume is distinct from b.volume) as volume_mismatches
          from read_parquet(?) a join read_parquet(?) b using(ticker,end_period_ts)
        """,
                [str(root / "mirror/quote_history/*.parquet"), str(root / "official/*.parquet")],
            )
            .df()
            .to_dict("records")[0]
        )
        if overlap["settlement_mismatches"]:
            raise ValueError("Official/mirror outcome mismatch")
        ref = counts(
            c,
            root / "underlying/*/*.parquet",
            "select count(*) as bars,min(end_period_ts) as first_bar,max(end_period_ts) as last_bar from read_parquet(?)",
        )[0]
        perp = counts(
            c,
            root / "perps/*.parquet",
            "select count(*) as bars,min(end_period_ts) as first_bar,max(end_period_ts) as last_bar from read_parquet(?)",
        )[0]
        ticks = {}
        for source in ("kalshi", "brti", "spot", "clock_offsets"):
            ticks[source] = counts(
                c,
                root / f"ticks/{source}/*/*.parquet",
                "select count(*) as rows from read_parquet(?,union_by_name=true)",
            )[0]["rows"]
    cutoff = epoch(get_historical_cutoff()["market_settled_ts"])
    matches = mismatches = missing = 0
    for d in ("2026-07-27", "2026-08-17", "2026-09-08", "2026-10-05"):
        f = pd.read_parquet(root / "mirror/quote_history" / (d + ".parquet"))
        for _, g in f.groupby("coin"):
            ticker = sorted(g.ticker.unique())[len(g.ticker.unique()) // 2]
            local = g[g.ticker == ticker].set_index("end_period_ts")
            m = local.iloc[0]
            raw = get_market_candlesticks(
                m.series,
                ticker,
                start_ts=int(m.open_ts),
                end_ts=int(m.close_ts),
                archived=m.close_ts < cutoff,
            )
            for bar in raw:
                ts = bar["end_period_ts"]
                if ts not in local.index:
                    missing += 1
                    continue
                official = np.array(
                    [
                        float(bar[k].get("close_dollars", bar[k].get("close")) or "nan")
                        for k in ("yes_bid", "yes_ask")
                    ]
                )
                mirror = local.loc[ts, ["yes_bid", "yes_ask"]].to_numpy(dtype=float)
                matches += 1
                mismatches += int(not np.allclose(official, mirror, equal_nan=True, atol=1e-8))
    out = {
        "sampled_trade_check": check_trades(
            root, epoch(get_historical_cutoff()["trades_created_ts"])
        ),
        "official_terms": terms,
        "quoted_markets": quote,
        "trade_tape": flow,
        "overlap": overlap,
        "spot_and_perp_reference": ref,
        "kalshi_perps": perp,
        "tick_archive": ticks,
        "sampled_exchange_check": {
            "bars": matches,
            "quote_differences": mismatches,
            "missing_in_mirror": missing,
        },
        "quote_days": len(list((root / "mirror/quote_history").glob("*.parquet"))),
        "official_days": len(list((root / "official").glob("*.parquet"))),
        "tape_days": len(list((root / "flow").glob("*.parquet"))),
        "assembled_at": datetime.now(UTC).isoformat(),
    }
    (root / "audit.json").write_text(json.dumps(out, indent=2) + "\n")
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    audit(parser.parse_args().root)
