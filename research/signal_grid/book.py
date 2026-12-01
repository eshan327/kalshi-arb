"""Test order-flow and queue signals against received size-bearing best quotes."""

import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd
from panel_data import download, index
from panel_search import fees

from .data import ROOT, terms

REPO = "KalshiEye/kalshi-order-book-sample"
REV = "8c58ad4660a8f81007df56837db9b7ab6c24a602"
SIGNALS = [
    "imbalance",
    "ofi",
    "depletion",
    "replenishment",
    "spread_contraction",
    "momentum_confirm",
    "imbalance_change",
    "microprice_reversal",
]


def inputs():
    data = ROOT / "book"
    data.mkdir(parents=True, exist_ok=True)
    for m in index(REPO, REV):
        name = m["rfilename"]
        if name.endswith(".parquet") and (
            "/incidents/" in name
            or ("/bbo/" in name and any(f"series=KX{c}15M" in name for c in ("BTC", "ETH")))
        ):
            download(REPO, REV, m, data / Path(name).name)
    return data


def valid_book(clock, ts, bid, ask, bs, az, hours):
    ind = np.searchsorted(ts, clock, side="right") - 1
    j = np.maximum(ind, 0)
    valid = (
        (ind >= 0)
        & (clock - ts[j] <= 2)
        & (bid[j] >= 0)
        & (bid[j] < ask[j])
        & (ask[j] <= 1)
        & (bs[j] > 0)
        & (az[j] > 0)
        & ~np.isin(np.floor(ts[j] / 3600), list(hours))
    )
    return j, valid


def grid(root, day):
    event = terms(("BTC", "ETH")).set_index("ticker")
    events = []
    inc = next(root.glob(f"*incident*{day}*.parquet"))
    hours = set(
        pd.to_datetime(pd.read_parquet(inc).hour_start, utc=True).astype("int64") // (10**9 * 3600)
    )
    for file in sorted(root.glob(f"bbo-*{day}.parquet")):
        with duckdb.connect() as db:
            f = db.execute(
                """select ticker,greatest(epoch(ts_recv),epoch(ts_venue)) as ts,
                        yes_bid::double bid,yes_ask::double ask,yes_bid_size::double bs,yes_ask_size::double asz
                        from read_parquet(?,file_row_number=true) order by ticker,ts,file_row_number""",
                [str(file)],
            ).df()
        for ticker, g in f.groupby("ticker", sort=False):
            if ticker not in event.index:
                continue
            term = event.loc[ticker]
            cl = term.close_ts
            d = np.arange(cl - 720, cl - 119, 5)
            d = d[
                (d // 86400 == pd.Timestamp(day, tz="UTC").timestamp() // 86400)
                & ~np.isin(d // 3600, list(hours))
                & ~np.isin((d + 31) // 3600, list(hours))
            ]
            if not len(d):
                continue
            ts = g.ts.to_numpy()
            bid = g.bid.to_numpy()
            ask = g.ask.to_numpy()
            bs = g.bs.to_numpy()
            az = g.asz.to_numpy()
            if np.nanmax(ask) > 1.00001:
                raise ValueError("Expected dollar quotes")
            change = np.r_[
                0,
                (bid[1:] >= bid[:-1]) * bs[1:]
                - (bid[1:] <= bid[:-1]) * bs[:-1]
                - (ask[1:] <= ask[:-1]) * az[1:]
                + (ask[1:] >= ask[:-1]) * az[:-1],
            ]
            csum = np.cumsum(np.nan_to_num(change))
            absum = np.cumsum(np.nan_to_num(abs(change)))

            (j, v), (k, prev), (ent, ev), (ex, xv) = [
                valid_book(clock, ts, bid, ask, bs, az, hours)
                for clock in (d, d - 5, d + 1, d + 31)
            ]
            bal = (bs[j] - az[j]) / (bs[j] + az[j])
            old = (bs[k] - az[k]) / (bs[k] + az[k])
            slope = np.sign((ask[j] + bid[j]) - (ask[k] + bid[k]))
            fall_bid = np.maximum(bs[k] - bs[j], 0) / np.maximum(1, bs[k])
            fall_ask = np.maximum(az[k] - az[j], 0) / np.maximum(1, az[k])
            grow_bid = np.maximum(bs[j] - bs[k], 0) / np.maximum(1, bs[j])
            grow_ask = np.maximum(az[j] - az[k], 0) / np.maximum(1, az[j])
            unchanged = (bid[j] == bid[k]) & (ask[j] == ask[k])
            vals = {
                "imbalance": bal,
                "ofi": (csum[j] - csum[k]) / np.maximum(1, absum[j] - absum[k]),
                "depletion": (fall_ask - fall_bid) * unchanged,
                "replenishment": (grow_bid - grow_ask) * unchanged,
                "spread_contraction": bal * ((ask[j] - bid[j]) < (ask[k] - bid[k]) - 0.00001),
                "momentum_confirm": bal * (slope == np.sign(bal)),
                "imbalance_change": (bal - old) / 2,
                "microprice_reversal": bal * (slope == -np.sign(bal)),
            }
            out = pd.DataFrame(
                dict(ticker=ticker, coin=term.coin, t=d, y=int(term.result == "yes"), **vals)
            )
            for side, cap, px, size, sale, exit_size in (
                ("yes", ask[j], ask[ent], az[ent], bid[ex], bs[ex]),
                ("no", 1 - bid[j], 1 - bid[ent], bs[ent], 1 - ask[ex], az[ex]),
            ):
                filled = ev & (size >= 1) & (px <= cap + 1e-9) & (px > 0) & (px < 1)
                out["cap_" + side] = cap
                out["entry_" + side] = np.where(filled, px, np.nan)
                out["exit_" + side] = np.where(xv & (exit_size >= 1), sale, np.nan)
            events.append(
                out[v & prev & (ask[j] - bid[j] <= 0.05000001) & (bid[j] > 0) & (ask[j] < 1)]
            )
    return pd.concat(events, ignore_index=True)


def orders(f, name, sign, cut, exit_type):
    s = sign * f[name]
    g = f[s.abs() >= cut].sort_values("t").drop_duplicates("ticker").copy()
    yes = sign * g[name] > 0
    g["side"] = np.where(yes, "yes", "no")
    e = np.where(yes, g.entry_yes, g.entry_no)
    payout = np.where(yes, g.y, 1 - g.y)
    sale = payout if exit_type == "settle" else np.where(yes, g.exit_yes, g.exit_no)
    g["missing_exit"] = np.isfinite(e) & ~np.isfinite(sale)
    sale = np.nan_to_num(sale)
    g["price"] = e
    g["proceeds"] = sale
    g["net"] = np.where(
        np.isfinite(e), sale - e - fees(e) - (fees(sale) if exit_type != "settle" else 0), 0
    )
    g["stress"] = g.net - np.isfinite(e) * (0.01 if exit_type == "settle" else 0.02)
    return g[["ticker", "coin", "t", "side", "price", "proceeds", "missing_exit", "net", "stress"]]


def select():
    f = grid(inputs(), "2026-10-13")
    rows = []
    for name in SIGNALS:
        for sign in (1, -1):
            for cut in (0.25, 0.60, 0.85):
                for exit_type in ("settle", "30s"):
                    g = orders(f, name, sign, cut, exit_type)
                    rows.append(
                        {
                            "signal": name,
                            "sign": sign,
                            "cut": cut,
                            "exit": exit_type,
                            "orders": len(g),
                            "fills": int(g.price.notna().sum()),
                            "stress": g.stress.sum(),
                            "net": g.net.sum(),
                        }
                    )
    r = pd.DataFrame(rows)
    r["active"] = r.fills >= 10
    r = r.sort_values(
        ["active", "stress", "signal", "sign", "cut", "exit"],
        ascending=[False, False, True, False, True, True],
    )
    r.to_csv(ROOT / "book-trials.csv", index=False)
    row = r.iloc[0]
    return {
        "signal": row.signal,
        "sign": int(row.sign),
        "cut": row.cut,
        "exit": row.exit,
        "trials": len(rows),
        "eligible_books": len(f),
        "validation_stress": row.stress,
        "validation_fills": int(row.fills),
    }


def evaluate():
    cfg = json.loads(Path(__file__).with_name("selection.json").read_text())["book"]
    f = grid(ROOT / "book", "2026-10-25")
    g = orders(f, cfg["signal"], cfg["sign"], cfg["cut"], cfg["exit"])
    g.to_csv(ROOT / "book-transfer-orders.csv", index=False)
    secondary = []
    for rule in cfg["secondary"]:
        z = orders(f, rule["signal"], rule["sign"], rule["cut"], rule["exit"])
        secondary.append(
            {
                **rule,
                "orders": len(z),
                "fills": int(z.price.notna().sum()),
                "net": z.net.sum(),
                "stress": z.stress.sum(),
            }
        )
    (ROOT / "book-results.json").write_text(
        json.dumps(
            {
                "secondary": secondary,
                "eligible_books": len(f),
                "orders": len(g),
                "fills": int(g.price.notna().sum()),
                "net": g.net.sum(),
                "stress": g.stress.sum(),
                "missing_exits": int(g.missing_exit.sum()),
            },
            indent=2,
        )
        + "\n"
    )
