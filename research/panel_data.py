"""Build a resumable archive of 15-minute Kalshi quotes, terms, tick history and reference bars."""

import argparse
import hashlib
import io
import os
import tempfile
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pandas as pd
import requests

from core.config import API_BASE_URL, KALSHI_ENV
from core.markets import MARKET_PROFILES
from data.kalshi_rest import (
    _get_json,
    get_batch_candlesticks,
    get_historical_cutoff,
    get_market_candlesticks,
    get_settled_markets,
)

QUOTE_REPO = "papylove/kalshi-15m-data"
QUOTE_SHA = "7b6e986c29a342e975b24c84965a325955ec21ab"
TICK_REPO = "narutowindy/kalshiBTC15min"
TICK_SHA = "6c729b59f42e002fc8fe9dce2fe5abbda86a1d11"
TRADE_REPO = "TimeSeventeen/Kalshi"
TRADE_SHA = "a8660e12c44feb2e9542e40d7e741b72d90d96c4"
FIRST = date(2026, 7, 23)
LAST = date(2026, 11, 26)
BINANCE_LAST = date(2026, 11, 25)  # Last complete UTC day published at retrieval.
COLUMNS = [
    "coin",
    "ticker",
    "open_ts",
    "close_ts",
    "end_period_ts",
    "yes_bid",
    "yes_ask",
    "last",
    "mean",
    "volume",
    "open_interest",
    "result",
    "floor_strike",
    "expiration_value",
]


def epoch(s):
    return int(datetime.fromisoformat(str(s)).timestamp())


def stamp(d):
    return int(datetime.combine(d, datetime.min.time(), UTC).timestamp())


def days(first, last):
    return (first + timedelta(days=i) for i in range((last - first).days + 1))


def store_frame(frame, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".pending")
    frame.to_parquet(tmp, index=False, compression="zstd")
    os.replace(tmp, path)


def get(url, **kwargs):
    for n in range(5):
        try:
            r = requests.get(url, timeout=(15, 90), **kwargs)
            if r.status_code in (429, 500, 502, 503, 504):
                r.raise_for_status()
            return r
        except (requests.ConnectionError, requests.Timeout, requests.HTTPError):
            if n == 4:
                raise
            time.sleep(2**n)


def index(repo, rev):
    r = get(f"https://huggingface.co/api/datasets/{repo}/revision/{rev}", params={"blobs": "true"})
    r.raise_for_status()
    return r.json()["siblings"]


def download(repo, rev, meta, dest):
    dest.parent.mkdir(parents=True, exist_ok=True)
    expected = meta.get("lfs", {}).get("sha256")

    def digest():
        return (
            hashlib.sha256()
            if expected
            else hashlib.sha1(f"blob {meta['size']}".encode() + bytes(1))
        )

    key = expected or meta["blobId"]
    if dest.exists() and dest.stat().st_size == meta["size"]:
        h = digest()
        with dest.open("rb") as f:
            for chunk in iter(lambda: f.read(2**20), b""):
                h.update(chunk)
        if h.hexdigest() == key:
            return
    tmp = dest.with_suffix(".partial")
    with get(
        f"https://huggingface.co/datasets/{repo}/resolve/{rev}/{meta['rfilename']}", stream=True
    ) as r:
        r.raise_for_status()
        h = digest()
        with tmp.open("wb") as f:
            for chunk in r.iter_content(2**20):
                h.update(chunk)
                f.write(chunk)
    if tmp.stat().st_size != meta["size"] or h.hexdigest() != key:
        raise ValueError(f"Invalid release hash for {dest}")
    os.replace(tmp, dest)


def archive(root, ticks=False):
    repo, rev = (TICK_REPO, TICK_SHA) if ticks else (QUOTE_REPO, QUOTE_SHA)
    items = index(repo, rev)

    def one(meta):
        name = meta["rfilename"]
        types = (
            ("kalshi/", "brti/", "spot/", "clock_offsets/")
            if ticks
            else ("quote_history/", "spot_history/")
        )
        if name.startswith(types):
            download(repo, rev, meta, root / ("ticks" if ticks else "mirror") / name)

    with ThreadPoolExecutor(4) as pool:
        list(pool.map(one, items))


def official(root, first=date(2026, 9, 27), last=LAST):
    if KALSHI_ENV != "prod":
        raise ValueError("Use KALSHI_ENV=prod for official history")
    cutoff = epoch(get_historical_cutoff()["market_settled_ts"])
    metas = []
    for asset, profile in MARKET_PROFILES.items():
        dest = root / "terms" / f"{asset}.parquet"
        if not dest.exists():
            info = _get_json(f"{API_BASE_URL}/series/{profile.kalshi_series_ticker}")["series"]
            if info["fee_type"] != "quadratic" or float(info["fee_multiplier"]) != 1:
                raise ValueError(f"Unexpected series fee for {asset}")
            rows = get_settled_markets(profile.kalshi_series_ticker)
            data = [
                (
                    asset,
                    m["ticker"],
                    epoch(m["open_time"]),
                    epoch(m["close_time"]),
                    pd.Timestamp(m["settlement_ts"]).timestamp(),
                    m["result"],
                    m.get("floor_strike"),
                    m.get("expiration_value"),
                )
                for m in rows
                if m.get("settlement_ts")
                and m.get("result") in {"yes", "no"}
                and m.get("close_time")
                and m.get("open_time")
            ]
            frame = pd.DataFrame(
                data,
                columns=[
                    "coin",
                    "ticker",
                    "open_ts",
                    "close_ts",
                    "settled_ts",
                    "result",
                    "floor_strike",
                    "expiration_value",
                ],
            )
            for col in ("floor_strike", "expiration_value"):
                frame[col] = pd.to_numeric(frame[col], errors="coerce")
            store_frame(frame, dest)
        metas.append(pd.read_parquet(dest))
    terms = pd.concat(metas).drop_duplicates("ticker").set_index("ticker")
    terms = terms[(terms.close_ts - terms.open_ts) == 900]
    for day in days(first, last):
        dest = root / "official" / f"{day}.parquet"
        if dest.exists():
            continue
        t = stamp(day)
        mkts = terms[terms.open_ts.between(t, t + 86400 - 1)].sort_values("open_ts")
        records = []
        for _, hour in mkts.groupby(mkts.open_ts // 3600):
            for left in range(0, len(hour), 80):
                batch = hour.iloc[left : left + 80]
                live = batch[batch.settled_ts >= cutoff]
                groups = (
                    get_batch_candlesticks(
                        list(live.index), int(live.open_ts.min()), int(live.close_ts.max())
                    )
                    if len(live)
                    else {}
                )
                for ticker, m in batch[batch.settled_ts < cutoff].iterrows():
                    groups[ticker] = get_market_candlesticks(
                        "KX" + m.coin + "15M",
                        ticker,
                        start_ts=int(m.open_ts),
                        end_ts=int(m.close_ts),
                        archived=True,
                    )
                for ticker, bars in groups.items():
                    m = batch.loc[ticker]
                    for bar in bars:
                        ts = bar["end_period_ts"]
                        if not m.open_ts < ts <= m.close_ts:
                            continue

                        def value(k, field, bar=bar):
                            data = bar.get(k) or {}
                            return data.get(field + "_dollars", data.get(field))

                        records.append(
                            (
                                m.coin,
                                ticker,
                                m.open_ts,
                                m.close_ts,
                                ts,
                                value("yes_bid", "close"),
                                value("yes_ask", "close"),
                                value("price", "close"),
                                value("price", "mean"),
                                bar.get("volume_fp", bar.get("volume")),
                                bar.get("open_interest_fp", bar.get("open_interest")),
                                m.result,
                                m.floor_strike,
                                m.expiration_value,
                            )
                        )
        frame = pd.DataFrame(records, columns=COLUMNS)
        for col in COLUMNS[5:]:
            if col != "result":
                frame[col] = pd.to_numeric(frame[col], errors="coerce")
        if frame.duplicated(["ticker", "end_period_ts"]).any():
            raise ValueError("Duplicate official quote")
        store_frame(frame, dest)
        print(day, len(mkts), len(frame), flush=True)


def binance(root):
    def asset_data(asset):
        pair = ("TON" if asset == "TON" else asset) + "USDT"
        for month in pd.period_range("2025-10", "2026-11", freq="M"):
            stem = f"{pair}-1m-"
            specs = (
                [("monthly", str(month))]
                if str(month) != "2026-11"
                else [("daily", str(d)) for d in days(date(2026, 11, 1), BINANCE_LAST)]
            )
            for freq, dt in specs:
                dst = root / "underlying" / asset / (dt + ".parquet")
                if dst.exists():
                    continue
                url = f"https://data.binance.vision/data/futures/um/{freq}/klines/{pair}/1m/{stem}{dt}.zip"
                chk = get(url + ".CHECKSUM")
                if chk.status_code == 404:
                    continue
                chk.raise_for_status()
                r = get(url)
                r.raise_for_status()
                if hashlib.sha256(r.content).hexdigest() != chk.text.split()[0]:
                    raise ValueError(url)
                with zipfile.ZipFile(io.BytesIO(r.content)) as z, z.open(z.namelist()[0]) as f:
                    data = pd.read_csv(
                        f, header=None, usecols=[0, 1, 2, 3, 4, 5, 7, 8, 10], dtype=str
                    )
                data.columns = [
                    "start",
                    "open",
                    "high",
                    "low",
                    "close",
                    "volume",
                    "notional",
                    "trades",
                    "taker_notional",
                ]
                data = data.apply(pd.to_numeric, errors="coerce").dropna()
                data["end_period_ts"] = (data.pop("start") // 1000 + 60).astype("int64")
                if data.end_period_ts.duplicated().any() or (data.end_period_ts % 60 != 0).any():
                    raise ValueError(url)
                store_frame(data, dst)

    with ThreadPoolExecutor(4) as pool:
        list(pool.map(asset_data, [a for a, p in MARKET_PROFILES.items() if p.index_id]))


def perps(root):
    from data.kalshi_perps import get_perps

    markets = {m["ticker"]: m for m in get_perps("/markets", limit=1000)["markets"]}
    for asset in MARKET_PROFILES:
        ticker = f"KX{asset}PERP"
        if ticker not in markets:
            continue
        size = float(markets[ticker]["contract_size"])
        first, last = stamp(date(2025, 12, 10)), stamp(LAST + timedelta(days=1))
        path = f"/markets/{ticker}/candlesticks"
        dst = root / "perps" / (asset + ".parquet")
        if dst.exists():
            continue
        coarse = get_perps(path, start_ts=first, end_ts=last, period_interval=1440)["candlesticks"]
        if not coarse:
            continue
        first = max(first, min(c["end_period_ts"] for c in coarse) - 86400)
        parts = []
        for start in range(first, last, 3 * 86400):
            end = min(last, start + 3 * 86400)
            cache = root / "perps_chunks" / asset / f"{start}.parquet"
            if not cache.exists():
                bars = get_perps(path, start_ts=start, end_ts=end, period_interval=1)[
                    "candlesticks"
                ]
                records = [
                    (
                        b["end_period_ts"],
                        (b.get("bid") or {}).get("close"),
                        (b.get("ask") or {}).get("close"),
                        b.get("volume"),
                        b.get("open_interest"),
                    )
                    for b in bars
                    if start < b["end_period_ts"] <= end
                ]
                f = pd.DataFrame(
                    records, columns=["end_period_ts", "bid", "ask", "volume", "open_interest"]
                ).apply(pd.to_numeric)
                f[["bid", "ask"]] = f[["bid", "ask"]] / size
                store_frame(f, cache)
            parts.append(pd.read_parquet(cache))
        fund = []
        for left in range(first, last, 28 * 86400):
            data = get_perps(
                "/funding_rates/historical",
                ticker=ticker,
                start_ts=left,
                end_ts=min(last, left + 28 * 86400),
            )
            fund.extend(
                (epoch(r["funding_time"]), float(r["funding_rate"]))
                for r in data["funding_rates"]
                if r["market_ticker"] == ticker
            )
        store_frame(
            pd.DataFrame(fund, columns=["ts", "rate"]).drop_duplicates(),
            root / "funding" / (asset + ".parquet"),
        )
        f = pd.concat(parts, ignore_index=True)
        if f.end_period_ts.duplicated().any():
            raise ValueError(ticker)
        store_frame(f, dst)
        print(asset, len(f), len(fund), flush=True)


def flow(root):
    import duckdb

    items = index(TRADE_REPO, TRADE_SHA)
    earliest = "2025_12_10"
    files = [
        m
        for m in items
        if m["rfilename"].startswith("daily/")
        and earliest <= Path(m["rfilename"]).stem <= "2026_11_26"
    ]
    # Process paired quote dates first. Earlier tape supplies pretraining history.
    files.sort(key=lambda m: (Path(m["rfilename"]).stem < "2026_07_23", m["rfilename"]))
    series = tuple(p.kalshi_series_ticker for p in MARKET_PROFILES.values())

    def one(meta):
        day = Path(meta["rfilename"]).stem.replace("_", "-")
        out = root / "flow" / (day + ".parquet")
        if out.exists():
            return
        with tempfile.TemporaryDirectory(dir=root, prefix=".flow-") as tmp:
            raw = Path(tmp) / "daily.parquet"
            download(TRADE_REPO, TRADE_SHA, meta, raw)
            with duckdb.connect(config={"threads": 2}) as con:
                frame = con.execute(
                    """
                    with tape as (
                        select ticker, floor(epoch(created_time)/60)::bigint*60+60 as end_period_ts,
                               created_time, trade_id, taker_side, count as qty,
                               coalesce(try_cast(yes_price_dollars as double),yes_price/100) as px
                        from read_parquet(?) where split_part(ticker,'-',1) in (select unnest(?))
                    )
                    select ticker,end_period_ts,count(*) as prints,sum(qty) as quantity,
                           sum(case when taker_side='yes' then qty else 0 end) as yes_qty,
                           sum(case when taker_side='no' then qty else 0 end) as no_qty,
                           sum(qty*px)/sum(qty) as trade_vwap,
                           arg_max(px,struct_pack(t:=created_time,id:=trade_id)) as trade_last,
                           min(px) as trade_low,max(px) as trade_high
                    from tape where qty>0 and px between 0 and 1
                    group by ticker,end_period_ts order by ticker,end_period_ts
                """,
                    [str(raw), series],
                ).df()
        store_frame(frame, out)
        return day, len(frame), int(frame.prints.sum())

    with ThreadPoolExecutor(3) as pool:
        for r in pool.map(one, files):
            if r:
                print(*r, flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("task", choices=["mirror", "ticks", "official", "underlying", "flow", "perps"])
    p.add_argument("root", type=Path)
    p.add_argument("--first", type=date.fromisoformat, default=date(2026, 9, 27))
    p.add_argument("--last", type=date.fromisoformat, default=LAST)
    a = p.parse_args()
    if a.task in {"mirror", "ticks"}:
        archive(a.root, ticks=a.task == "ticks")
    elif a.task == "official":
        official(a.root, a.first, a.last)
    elif a.task == "flow":
        flow(a.root)
    elif a.task == "perps":
        perps(a.root)
    else:
        binance(a.root)
