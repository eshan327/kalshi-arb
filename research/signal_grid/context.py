"""Build daily, lagged macro, options and futures-positioning inputs."""

import hashlib
import io
import json
import zipfile
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd
import requests
from panel_data import store_frame
from perps_portability import BASE, get

from .data import ROOT

DATES = pd.date_range("2021-10-01", "2026-10-31", tz="UTC")
FRED = "https://fred.stlouisfed.org/graph/fredgraph.csv"
DVOL = "https://www.deribit.com/api/v2/public/get_volatility_index_data"


def collect():
    dest = ROOT / "context"
    dest.mkdir(parents=True, exist_ok=True)
    meta = {}
    resp = requests.get(
        FRED,
        params={
            "id": "DGS2,DGS10,VIXCLS,SP500,DTWEXBGS,DCOILWTICO",
            "cosd": "2021-06-01",
            "coed": "2026-10-31",
        },
        timeout=40,
    )
    resp.raise_for_status()
    with zipfile.ZipFile(io.BytesIO(resp.content)) as z:
        frames = [
            pd.read_csv(z.open(n)).set_index("observation_date")
            for n in z.namelist()
            if n.endswith(".csv")
        ]
    data = pd.concat(frames, axis=1).apply(pd.to_numeric, errors="coerce")
    data.index = pd.to_datetime(data.index, utc=True)
    data = data.reindex(DATES).ffill(limit=5).shift(4)
    data.index = data.index.astype("int64") // 10**9
    store_frame(data.rename_axis("day").reset_index(), dest / "macro.parquet")
    meta["macro"] = {"url": resp.url, "sha256": hashlib.sha256(resp.content).hexdigest()}
    for c in ("BTC", "ETH"):
        groups = []
        for dates in np.array_split(DATES, 8):
            r = requests.get(
                DVOL,
                params={
                    "currency": c,
                    "resolution": "1D",
                    "start_timestamp": int(dates[0].timestamp() * 1000),
                    "end_timestamp": int((dates[-1] + pd.Timedelta(days=1)).timestamp() * 1000) - 1,
                },
                timeout=35,
            )
            r.raise_for_status()
            raw = r.json()["result"]
            if raw.get("continuation"):
                raise ValueError("Incomplete DVOL page")
            groups.extend(raw["data"])
            meta[r.url] = hashlib.sha256(r.content).hexdigest()
        g = pd.DataFrame(groups, columns=["day", "open", "high", "low", "iv"]).drop_duplicates()
        g["day"] = g.day // 1000
        if g.day.duplicated().any():
            raise ValueError("Overlapping volatility bars")
        store_frame(g, dest / (c + "-iv.parquet"))
    (dest / "official-sources.json").write_text(json.dumps(meta, indent=2))

    def metric(job):
        c, date = job
        d = str(date.date())
        sym = c + "USDT"
        path = dest / "positioning" / c / (d + ".json")
        if path.exists():
            return
        url = f"{BASE}/futures/um/daily/metrics/{sym}/{sym}-metrics-{d}.zip"
        raw = get(url)
        row = {"day": int(date.timestamp()), "url": url, "available": False}
        if raw is not None:
            digest = hashlib.sha256(raw).hexdigest()
            if get(url + ".CHECKSUM").decode().split()[0] != digest:
                raise ValueError(url)
            with zipfile.ZipFile(io.BytesIO(raw)) as z:
                f = pd.read_csv(z.open(z.namelist()[0]))
                t = pd.to_datetime(f.create_time, utc=True)
            f = f[(t >= date) & (t < date + pd.Timedelta(days=1))].copy()
            f["at"] = t.loc[f.index]
            if len(f):
                last = f.sort_values("at").iloc[-1]
                if (date + pd.Timedelta(days=1) - last["at"]).total_seconds() <= 1800:
                    row.update(
                        available=True,
                        oi=last.get("sum_open_interest"),
                        top=last.get("sum_toptrader_long_short_ratio"),
                        retail=last.get("count_long_short_ratio"),
                        taker=last.get("sum_taker_long_short_vol_ratio"),
                    )
            row["sha256"] = digest
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".pending")
        tmp.write_text(json.dumps(row))
        tmp.replace(path)

    with ThreadPoolExecutor(14) as pool:
        for c in ("BTC", "ETH"):
            list(pool.map(metric, [(c, d) for d in DATES]))
            print("positioning", c, flush=True)
            raw = [
                json.loads(p.read_text()) for p in sorted((dest / "positioning" / c).glob("*.json"))
            ]
            store_frame(pd.DataFrame(raw), dest / (c + "-positioning.parquet"))


def context_signals(d):
    root = ROOT / "context"
    close = d["close"]
    idx = close.index
    frame = pd.read_parquet(root / "macro.parquet").set_index("day").reindex(idx)

    def broadcast(series):
        return pd.DataFrame(
            np.repeat(series.to_numpy()[:, None], close.shape[1], axis=1),
            index=idx,
            columns=close.columns,
        )

    r = np.log(close).diff(7)
    out = {}
    for col in ("SP500", "DTWEXBGS", "VIXCLS", "DCOILWTICO", "DGS2", "DGS10"):
        for n in (1, 5, 20):
            s = frame[col].diff(n)
            out[f"{col}_change{n}"] = broadcast(s)
            out[f"{col}_trend{n}"] = r.mul(np.sign(s), axis=0)
    slope = frame.DGS10 - frame.DGS2
    out["curve_slope"] = broadcast(slope)
    out["curve_change"] = broadcast(slope.diff(5))
    for c in ("BTC", "ETH"):
        iv = pd.read_parquet(root / (c + "-iv.parquet")).set_index("day").iv.reindex(idx) / 100
        realized = (d["rv"][c].rolling(14).mean() * 365) ** 0.5
        pos = pd.read_parquet(root / (c + "-positioning.parquet")).set_index("day").reindex(idx)
        for name, s in {
            "iv_gap": iv - realized,
            "iv_shock": iv.diff(3),
            "iv_rank": iv - iv.rolling(28).median(),
            "oi_growth": np.log(pos.oi.where(pos.oi > 0)).diff(7),
            "crowd": np.log(pos.retail.where(pos.retail > 0)),
            "top_retail": np.log(pos.top.where(pos.top > 0) / pos.retail.where(pos.retail > 0)),
            "taker_bias": np.log(pos.taker.where(pos.taker > 0)),
        }.items():
            out[f"{c}_{name}"] = broadcast(s)
            out[f"{c}_{name}_trend"] = r.mul(np.sign(s), axis=0)
    return out
