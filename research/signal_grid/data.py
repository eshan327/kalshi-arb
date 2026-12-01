"""Acquire compact, replayable inputs for the binary and perpetual signal grid."""

import hashlib
import io
import json
import tempfile
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd
from panel_data import TRADE_REPO, TRADE_SHA, download, index, store_frame
from perps_portability import BASE, get
from quarterly_carry import archive

from data.kalshi_rest import candle_close, get_market_candlesticks

BINARY = ("BTC", "ETH", "SOL", "XRP", "BNB", "DOGE", "HYPE")
TRANSFER = ("PLATINUM", "PALLADIUM", "WTI", "NATGAS")
PERPS = ("BTC", "ETH", "SOL", "XRP", "ADA", "BCH", "LTC", "LINK")
EXTRA = ("AAVE", "UNI", "SUSHI", "CRV", "GRT", "COMP", "BAT", "ZRX")
ROOT = Path("output/signal-universe")
PANEL = Path("output/panel")


def stamp(day):
    return int(pd.Timestamp(day, tz="UTC").timestamp())


def terms(coins):
    return pd.concat(
        [pd.read_parquet(PANEL / "terms" / f"{c}.parquet") for c in coins], ignore_index=True
    ).query("close_ts-open_ts==900 and result in ['yes','no'] and settled_ts>=close_ts")


def quotes():
    g = terms(BINARY)
    g = g[
        g.close_ts.between(stamp("2026-03-18"), stamp("2026-07-13") - 1)
        & g.close_ts.mod(14400).eq(0)
    ]
    for day, group in g.groupby(g.close_ts // 86400):
        path = ROOT / "quotes" / f"{day}.parquet"
        if path.exists():
            continue
        rows = []
        for m in group.itertuples():
            bars = get_market_candlesticks(
                "KX" + m.coin + "15M",
                m.ticker,
                start_ts=m.open_ts,
                end_ts=m.close_ts,
                archived=True,
            )
            rows.extend(
                (
                    m.ticker,
                    b["end_period_ts"],
                    candle_close(b, "yes_bid"),
                    candle_close(b, "yes_ask"),
                )
                for b in bars
                if m.open_ts < b["end_period_ts"] <= m.close_ts
            )
        f = pd.DataFrame(rows, columns=["ticker", "end_period_ts", "yes_bid", "yes_ask"])
        f[["yes_bid", "yes_ask"]] = f[["yes_bid", "yes_ask"]].astype(float)
        if f.duplicated(["ticker", "end_period_ts"]).any():
            raise ValueError(path)
        store_frame(f, path)
        print("quotes", day, len(group), flush=True)


def prints(training_only=False, replication=False):
    instruments = terms(BINARY + TRANSFER)
    instruments = instruments[instruments.close_ts.mod(14400).eq(0)]
    items = index(TRADE_REPO, TRADE_SHA)

    def one(item):
        d = Path(item["rfilename"]).stem.replace("_", "-")
        start = stamp(d)
        ids = instruments[instruments.close_ts.between(start, start + 86400 + 900)].ticker.tolist()
        dest = ROOT / "prints" / (d + ".parquet")
        if dest.exists():
            return
        with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
            raw = Path(tmp) / "data.parquet"
            download(TRADE_REPO, TRADE_SHA, item, raw)
            with duckdb.connect(config={"threads": 2}) as db:
                f = db.execute(
                    """WITH tape AS (
                    SELECT ticker,epoch(created_time) as ts,
                      floor(epoch(created_time)/60)::bigint*60 as clock,taker_side,
                      coalesce(try_cast(yes_price_dollars as double),yes_price/100) as price,trade_id
                    FROM read_parquet(?) WHERE ticker IN (SELECT unnest(?))
                      AND count>=1 AND taker_side in ('yes','no'))
                    SELECT ticker,clock,taker_side,price FROM tape
                    WHERE ts-clock<2 AND price between 0 and 1
                    QUALIFY row_number() over(partition by ticker,clock,taker_side order by ts,trade_id)=1""",
                    [str(raw), ids],
                ).df()
        store_frame(f, dest)
        print("tape", d, len(f), flush=True)

    selected = []
    for x in items:
        if not x["rfilename"].startswith("daily/") or not x["rfilename"].endswith(".parquet"):
            continue
        day = Path(x["rfilename"]).stem.replace("_", "-")
        training = "2026-03-17" <= day < "2026-04-30"
        evaluated = "2026-04-30" <= day <= "2026-07-12" or "2026-10-31" <= day <= "2026-11-24"
        if (replication and "2026-09-27" <= day <= "2026-10-31") or (
            not replication and (training or (evaluated and not training_only))
        ):
            selected.append(x)
    ROOT.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(one, selected))


def summarize_minutes(k):
    k = k.sort_values("ts")
    k["day"] = k.ts // 86400 * 86400
    k["r2"] = np.log(k.close / k.open) ** 2
    k["down2"] = k.r2.where(k.close < k.open, 0)
    group = k.groupby("day")
    out = group.agg(
        open=("open", "first"),
        high=("high", "max"),
        low=("low", "min"),
        close=("close", "last"),
        volume=("volume", "sum"),
        notional=("notional", "sum"),
        buy=("buy_notional", "sum"),
        prints=("prints", "sum"),
        rv=("r2", "sum"),
        down=("down2", "sum"),
        minutes=("ts", "count"),
    )
    for hour in (6, 12, 18):
        out[f"close{hour}"] = k[k.ts % 86400 == hour * 3600 - 60].set_index("day").close
    arrival = k[k.ts % 86400 == 60].set_index("day")
    out["offer"] = arrival.high
    out["bid"] = arrival.low
    out["arrival"] = arrival.open
    out["buyvol"] = arrival.buy
    out["sellvol"] = arrival.volume - arrival.buy
    return out


def perps(coins=PERPS, first="2021-10"):
    feeds = ROOT / "reference"
    feeds.mkdir(parents=True, exist_ok=True)

    def monthly(job):
        c, month = job
        sym = c + "USDT"
        dst = ROOT / "perps" / c / (month + ".parquet")
        hedge = ROOT / "hedge" / c / (month + ".parquet")
        expected = pd.date_range(month + "-01", periods=pd.Period(month).days_in_month, tz="UTC")
        if (
            dst.exists()
            and len(pd.read_parquet(dst)) == len(expected)
            and (c not in PERPS or month < "2026-07" or hedge.exists())
        ):
            return
        prefix = f"{BASE}/futures/um/monthly"
        url = f"{prefix}/klines/{sym}/1m/{sym}-1m-{month}.zip"
        body = get(url)
        if body is None:
            raise ValueError(url)
        digest = hashlib.sha256(body).hexdigest()
        if digest != get(url + ".CHECKSUM").decode().split()[0]:
            raise ValueError(url)
        with zipfile.ZipFile(io.BytesIO(body)) as z, z.open(z.namelist()[0]) as raw:
            k = (
                pd.read_csv(
                    raw, header=None, usecols=[0, 1, 2, 3, 4, 5, 7, 8, 9, 10], low_memory=False
                )
                .apply(pd.to_numeric, errors="coerce")
                .dropna()
            )
        k.columns = [
            "ts",
            "open",
            "high",
            "low",
            "close",
            "volume",
            "notional",
            "prints",
            "buy",
            "buy_notional",
        ]
        k["ts"] = k.ts.astype("int64") // 1000
        if k.ts.duplicated().any():
            raise ValueError(url)
        seen = set(k.ts // 86400)
        additions = []
        for date in expected:
            if int(date.timestamp()) // 86400 not in seen:
                day = str(date.date())
                daily = archive(
                    feeds,
                    f"{BASE}/futures/um/daily/klines/{sym}/1m/{sym}-1m-{day}.zip",
                    [0, 1, 2, 3, 4, 5, 7, 8, 9, 10],
                    list(k.columns),
                )
                additions.append(daily)
        if additions:
            k = pd.concat([k, *additions], ignore_index=True)
        if c in PERPS and month >= "2026-07":
            store_frame(k[k.ts % 86400 == 120], hedge)
        out = summarize_minutes(k)
        f = archive(
            feeds,
            f"{prefix}/fundingRate/{sym}/{sym}-fundingRate-{month}.zip",
            [0, 2],
            ["ts", "rate"],
        ).sort_values("ts")
        marks = (
            archive(
                feeds,
                f"{prefix}/markPriceKlines/{sym}/1h/{sym}-1h-{month}.zip",
                [0, 1],
                ["ts", "mark"],
            )
            .set_index("ts")
            .mark.sort_index()
        )
        if f.ts.duplicated().any() or marks.index.has_duplicates:
            raise ValueError(month)
        f["mark"] = marks.reindex(f.ts, method="ffill", tolerance=60).to_numpy()
        for day in (
            pd.to_datetime(f.loc[f.mark.isna(), "ts"], unit="s", utc=True)
            .dt.strftime("%Y-%m-%d")
            .unique()
        ):
            extra = (
                archive(
                    feeds,
                    f"{BASE}/futures/um/daily/markPriceKlines/{sym}/1m/{sym}-1m-{day}.zip",
                    [0, 1],
                    ["ts", "mark"],
                )
                .set_index("ts")
                .mark
            )
            f["mark"] = f.mark.fillna(
                pd.Series(
                    extra.reindex(f.ts, method="ffill", tolerance=60).to_numpy(), index=f.index
                )
            )
        f["cash"] = f.rate * f.mark
        if f.cash.isna().any():
            raise ValueError(f"Unpriced funding {sym} {month}")
        f["day"] = f.ts // 86400 * 86400
        fg = f.groupby("day")
        out["rate"] = fg.rate.sum()
        out["cash"] = fg.cash.sum()
        out["before"] = (
            f[f.ts % 86400 <= 60].groupby("day").cash.sum().reindex(out.index, fill_value=0)
        )
        store_frame(f, ROOT / "funding" / c / (month + ".parquet"))
        store_frame(out.reset_index(), dst)
        dst.with_suffix(".json").write_text(
            json.dumps({"url": url, "sha256": digest, "rows": len(k)})
        )

    with ThreadPoolExecutor(6) as pool:
        for c in coins:
            list(
                pool.map(
                    monthly,
                    [(c, m) for m in pd.period_range(first, "2026-10", freq="M").astype(str)],
                )
            )
            print("perps", c, flush=True)
    terminal(coins)


def terminal(coins=PERPS):
    feeds = ROOT / "reference"
    for c in coins:
        sym = c + "USDT"
        for day in ("2023-12-31", "2024-12-31", "2025-12-31", "2026-10-31"):
            f = archive(
                feeds,
                f"{BASE}/futures/um/daily/klines/{sym}/1m/{sym}-1m-{day}.zip",
                [0, 1, 2, 3, 4, 5, 9],
                ["ts", "open", "high", "low", "close", "volume", "buy"],
            )
            row = f[f.ts == stamp(day) + 86340]
            if len(row) != 1:
                raise ValueError((c, day))
            store_frame(row, ROOT / "terminal" / c / (day + ".parquet"))


def transfer_tail():
    """Use official fractional trades for features and whole-lot prints for fills."""
    from panel_data import epoch

    from data.kalshi_rest import get_historical_cutoff, get_market_trades

    cutoff = epoch(get_historical_cutoff()["trades_created_ts"])
    start = stamp("2026-11-25")
    markets = terms(TRANSFER)
    markets = markets[
        markets.close_ts.between(start, stamp("2026-11-27") - 1) & markets.close_ts.mod(14400).eq(0)
    ]
    rows = []
    for m in markets.itertuples():
        if m.close_ts <= start:
            continue
        for tr in get_market_trades(
            ticker=m.ticker, min_ts=m.open_ts, max_ts=m.close_ts, cutoff_ts=cutoff
        ):
            ts = pd.Timestamp(tr["created_time"]).timestamp()
            qty = float(tr["count_fp"])
            if max(start, m.open_ts) <= ts < m.close_ts and qty > 0:
                rows.append(
                    (
                        m.ticker,
                        ts,
                        tr["trade_id"],
                        tr["taker_side"],
                        float(tr["yes_price_dollars"]),
                        qty,
                    )
                )
    ticks = (
        pd.DataFrame(rows, columns=["ticker", "ts", "id", "taker_side", "price", "quantity"])
        .drop_duplicates("id")
        .sort_values(["ts", "id"])
    )
    ticks["clock"] = ticks.ts.floordiv(60).astype(int) * 60
    prints = ticks[(ticks.ts - ticks.clock < 2) & (ticks.quantity >= 1)].drop_duplicates(
        ["ticker", "clock", "taker_side"]
    )
    store_frame(
        prints[["ticker", "clock", "taker_side", "price"]], ROOT / "transfer-prints.parquet"
    )
    ticks["end_period_ts"] = ticks.clock + 60
    ticks["yes_qty"] = ticks.quantity.where(ticks.taker_side == "yes", 0)
    ticks["notional"] = ticks.price * ticks.quantity
    flow = (
        ticks.groupby(["ticker", "end_period_ts"])[["quantity", "yes_qty", "notional"]]
        .sum()
        .reset_index()
    )
    flow["trade_vwap"] = flow.notional / flow.quantity
    store_frame(flow.drop(columns="notional"), ROOT / "transfer-flow.parquet")
