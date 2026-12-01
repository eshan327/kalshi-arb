"""Check a frozen candle policy against real transactions immediately after arrival."""

import argparse
import json
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd
from panel_data import TRADE_REPO, TRADE_SHA, download, index, stamp, store_frame
from panel_features import PRIMARY
from panel_search import TEST, fees, metrics


def collect(root):
    items = [m for m in index(TRADE_REPO, TRADE_SHA) if m["rfilename"].startswith("daily/2026_11_")]

    def one(meta):
        day = Path(meta["rfilename"]).stem.replace("_", "-")
        dest = root / "arrival_prints" / (day + ".parquet")
        if dest.exists():
            return
        with tempfile.TemporaryDirectory(dir=root, prefix=".arrival-") as stage:
            raw = Path(stage) / "file.parquet"
            download(TRADE_REPO, TRADE_SHA, meta, raw)
            with duckdb.connect(config={"threads": 2}) as con:
                f = con.execute(
                    """
                    with rows as (
                      select ticker,epoch(created_time) as at_ts,
                        floor(epoch(created_time)/60)::bigint*60 as clock,taker_side,count as size,
                        coalesce(try_cast(yes_price_dollars as double),yes_price/100) as price,trade_id
                      from read_parquet(?) where split_part(ticker,'-',1) in (select unnest(?))
                        and count>=1 and taker_side in ('yes','no')
                    ) select * exclude (trade_id) from rows where at_ts-clock < 2 and price between 0 and 1
                    qualify row_number() over(partition by ticker,clock,taker_side order by at_ts,trade_id)=1
                """,
                    [str(raw), ["KX" + a + "15M" for a in PRIMARY]],
                ).df()
        store_frame(f, dest)

    with ThreadPoolExecutor(3) as pool:
        list(pool.map(one, items))


def collect_selected(root):
    from panel_data import epoch

    from data.kalshi_rest import get_historical_cutoff, get_market_trades

    cutoff = epoch(get_historical_cutoff()["trades_created_ts"])
    policy = json.loads((root / "selection.json").read_text())["policy"]
    orders = pd.read_csv(root / "holdout-ledger-1.csv")
    orders = orders[orders.coin.isin(PRIMARY)]
    stored = []
    for day, g in orders.groupby(orders.ts // 86400):
        path = root / "exchange_arrivals" / f"{day}.parquet"
        if path.exists():
            continue
        for o in g.itertuples():
            arrivals = [(o.ts + 60, o.side)]
            if policy["exit"] == "short":
                arrivals.append((o.ts + 180, "no" if o.side == "yes" else "yes"))
            for clock, side in arrivals:
                trades = get_market_trades(
                    ticker=o.ticker, min_ts=clock, max_ts=clock + 2, cutoff_ts=cutoff
                )
                valid = sorted(
                    (
                        pd.Timestamp(t["created_time"]).timestamp(),
                        t["trade_id"],
                        float(t["yes_price_dollars"]),
                    )
                    for t in trades
                    if t["taker_side"] == side
                    and float(t["count_fp"]) >= 1
                    and clock <= pd.Timestamp(t["created_time"]).timestamp() < clock + 2
                )
                if valid:
                    stored.append((o.ticker, clock, side, valid[0][2]))
        store_frame(pd.DataFrame(stored, columns=["ticker", "clock", "taker_side", "price"]), path)
        stored = []
    return sorted((root / "exchange_arrivals").glob("*.parquet"))


def score(root, official=False):
    policy = json.loads((root / "selection.json").read_text())["policy"]
    o = pd.read_csv(root / "holdout-ledger-1.csv")
    o = o[o.coin.isin(PRIMARY)].copy()
    files = (
        collect_selected(root) if official else sorted((root / "arrival_prints").glob("*.parquet"))
    )
    if not files:
        raise ValueError("No transaction observations")
    covered = (
        np.arange(TEST // 86400, stamp(date(2026, 11, 27)) // 86400)
        if official
        else np.array([stamp(date.fromisoformat(p.stem)) // 86400 for p in files])
    )
    o = o[(o.ts // 86400).isin(covered)].copy()
    p = pd.read_parquet([str(f) for f in files]).set_index(["ticker", "clock", "taker_side"])
    yes = o.side == "yes"

    def observed(delta, side):
        idx = pd.MultiIndex.from_arrays([o.ticker, o.ts + delta, side])
        prices = p.price.reindex(idx).to_numpy()
        return np.where(yes, prices, 1 - prices)

    entry = observed(60, o.side)
    limit = np.where(yes, o.decision_ask, 1 - o.decision_bid)
    filled = np.isfinite(entry) & (entry > 0) & (entry < 1)
    if policy["entry"] == "limit":
        filled &= entry <= limit + 1e-6
    settle = policy["exit"] == "settle"
    sale = np.where(yes, o.y, 1 - o.y) if settle else observed(180, np.where(yes, "no", "yes"))
    o["missing_entry"] = ~np.isfinite(entry)
    o["missing_exit"] = filled & ~np.isfinite(sale)
    sale = np.nan_to_num(sale, nan=0.0)
    o["fees"] = np.where(filled, fees(entry) + (0 if settle else fees(sale)), 0.0)
    o["net"] = np.where(filled, sale - entry - o.fees, 0.0)
    o["stress"] = o.net - 0.01 * (1 + (not settle)) * filled
    o["filled"] = filled
    o["entry_price"] = entry
    o["sale"] = sale
    label = "exchange" if official else "print"
    o.to_csv(root / f"holdout-{label}-ledger.csv", index=False)
    if len(covered) != covered.max() - covered.min() + 1:
        raise ValueError("Discontinuous print coverage")
    result = metrics(o, TEST, (covered.max() + 1) * 86400)
    (root / f"{label}-check.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=["fetch", "score", "exchange"])
    p.add_argument("root", type=Path)
    a = p.parse_args()
    if a.action == "fetch":
        collect(a.root)
    else:
        score(a.root, official=a.action == "exchange")
