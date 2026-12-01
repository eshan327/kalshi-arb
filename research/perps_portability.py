"""Test frozen weekly rank signals on a disjoint, checksum-verified perpetual-futures archive."""

import argparse
import functools
import hashlib
import io
import json
import math
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd
import requests
from momentum_paper_exit import cash
from panel_data import store_frame
from weekly_cohorts import WEEK, ranks, targets

COINS = ["AVAX", "ATOM", "DOT", "ETC", "FIL", "ALGO", "XTZ", "EOS", "MANA", "SAND", "ICP", "AXS"]
MONTHS = pd.period_range("2022-12", "2025-12", freq="M").astype(str)
BASE = "https://data.binance.vision/data"
FEEDS = {
    "spot": ("spot/monthly/klines", "1h"),
    "trades": ("futures/um/monthly/klines", "1m"),
    "mark": ("futures/um/monthly/markPriceKlines", "1h"),
    "funding": ("futures/um/monthly/fundingRate", ""),
}


def get(url):
    for i in range(5):
        try:
            r = requests.get(url, timeout=45)
            if r.status_code == 404:
                return None
            r.raise_for_status()
            return r.content
        except requests.RequestException:
            if i == 4:
                raise
            time.sleep(2**i)


def unpack(body, kind, full_day=False):
    cols = {
        "spot": ["ts", "close"],
        "mark": ["ts", "mark"],
        "funding": ["ts", "rate"],
        "trades": ["ts", "open", "high", "low", "close", "buy", "sell"],
    }[kind]
    if body is None:
        return pd.DataFrame({k: pd.Series(dtype="int64" if k == "ts" else "float64") for k in cols})
    with zipfile.ZipFile(io.BytesIO(body)) as z, z.open(z.namelist()[0]) as file:
        use = {
            "spot": [0, 4],
            "mark": [0, 1],
            "funding": [0, 2],
            "trades": [0, 1, 2, 3, 4, 5, 9],
        }[kind]
        f = pd.read_csv(file, header=None, usecols=use, low_memory=False)
    f = f.apply(pd.to_numeric, errors="coerce").dropna()
    stamp = f[0].astype("int64")
    ts = (stamp // np.where(stamp > 10**14, 1000000, 1000)).astype("int64")
    if kind == "spot":
        f = pd.DataFrame({"ts": ts + 3600, "close": f[4]})
        f = f[f.ts % 86400 == 0]
    elif kind == "mark":
        f = pd.DataFrame({"ts": ts, "mark": f[1]})
    elif kind == "funding":
        f = pd.DataFrame({"ts": ts, "rate": f[2]})
    else:
        f = pd.DataFrame(
            {
                "ts": ts,
                "open": f[1],
                "high": f[2],
                "low": f[3],
                "close": f[4],
                "buy": f[9],
                "sell": (f[5] - f[9]).clip(lower=0),
            }
        )
        # Only the decision minute, both entry windows, and the five-hour exit window are needed.
        wd = (f.ts // 86400 + 3) % 7
        day = f.ts % 86400
        if not full_day:
            f = f[wd.isin([0, 2]) & ((day == 0) | day.between(3600, 6 * 3600 + 120))]
    if f.ts.duplicated().any():
        raise ValueError(f"Duplicate {kind} timestamp")
    return f[cols].sort_values("ts")


def fetch(root):
    def one(item):
        coin, month, kind = item
        dst = root / "input" / kind / coin / f"{month}.parquet"
        manifest = dst.with_suffix(".json")
        if dst.exists() and manifest.exists():
            return
        prefix, interval = FEEDS[kind]
        sym = coin + "USDT"
        part = interval or "fundingRate"
        url = "/".join(
            [BASE, prefix, sym, *([interval] if interval else []), f"{sym}-{part}-{month}.zip"]
        )
        body = get(url)
        digest = None
        if body is not None:
            official = get(url + ".CHECKSUM")
            digest = hashlib.sha256(body).hexdigest()
            if official is None or digest != official.decode().split()[0]:
                raise ValueError("Checksum mismatch " + url)
        f = unpack(body, kind)
        store_frame(f, dst)
        manifest.write_text(
            json.dumps(
                {
                    "source": url,
                    "sha256": digest,
                    "rows": len(f),
                    "status": "ok" if body is not None else "404",
                }
            )
        )

    with ThreadPoolExecutor(6) as pool:
        for coin in COINS:
            list(pool.map(one, [(coin, month, kind) for month in MONTHS for kind in FEEDS]))
            print(coin, flush=True)


def daily_archive(root, c, day, kind):
    path = root / "daily" / kind / c / (day + ".parquet")
    if not path.exists():
        sym = c + "USDT"
        source = "markPriceKlines" if kind == "mark" else "klines"
        url = f"{BASE}/futures/um/daily/{source}/{sym}/1m/{sym}-1m-{day}.zip"
        raw = get(url)
        if raw is not None:
            digest = hashlib.sha256(raw).hexdigest()
            if digest != get(url + ".CHECKSUM").decode().split()[0]:
                raise ValueError(url)
        store_frame(unpack(raw, kind, full_day=True), path)
    return pd.read_parquet(path).set_index("ts").sort_index()


def build(root):
    data = {}
    for c in COINS:
        data[c] = {}
        for kind in FEEDS:
            paths = sorted((root / "input" / kind / c).glob("*.parquet"))
            f = pd.read_parquet(paths).set_index("ts").sort_index()
            if f.index.has_duplicates:
                raise ValueError((c, kind))
            data[c][kind] = f
        fund = data[c]["funding"]
        # Funding timestamps can contain a few seconds of publication jitter.
        marks = data[c]["mark"].mark.reindex(fund.index, method="ffill", tolerance=60)
        missing = marks.index[marks.isna()]
        for day in sorted(set(pd.to_datetime(missing, unit="s", utc=True).strftime("%Y-%m-%d"))):
            daily = daily_archive(root, c, day, "mark")
            if not daily.empty:
                replacement = daily.mark.reindex(missing, method="ffill", tolerance=60)
                marks = marks.fillna(replacement)
        data[c]["funding"] = fund.assign(mark=marks)
        if c == "EOS":
            terminal = daily_archive(root, c, "2025-05-21", "trades")
            ts = int(pd.Timestamp("2025-05-21T08:59Z").timestamp())
            data[c]["terminal"] = terminal.loc[ts:ts]
    return data


def scores(data, t):
    mom = {}
    carry = {}
    mids = {}
    for c, d in data.items():
        bars = d["trades"]
        spot = d["spot"].close
        if t not in bars.index:
            continue
        mids[c] = bars.at[t, "open"]
        if t in spot.index and t - 28 * 86400 in spot.index:
            mom[c] = spot.at[t] / spot.at[t - 28 * 86400] - 1
        f = d["funding"].loc[t - 3600 - WEEK + 1 : t - 3600]
        if (
            len(f) > 1
            and f.index[-1] - f.index[0] >= 6 * 86400
            and np.diff(f.index).max() <= 12 * 3600
            and t - 3600 - f.index[-1] <= 12 * 3600
        ):
            carry[c] = -float(f.rate.sum())
    return {
        k: targets(v, mids)
        for k, v in ranks(pd.Series(mom, dtype=float), pd.Series(carry, dtype=float)).items()
    }


def leg(d, t, q, check):
    b = d["trades"]
    direction = 1 if q > 0 else -1
    buy = q > 0
    start = t + 3600
    at = start + 120
    end = at + WEEK
    r = {
        "filled": 0,
        "notional": 0.0,
        "net": 0.0,
        "stress": 0.0,
        "funding": 0.0,
        "fees": 0.0,
        "residual": 0,
        "unpriced": 0,
        "funding_gap": False,
    }
    if start not in b.index or at not in b.index:
        return r
    entry = b.loc[at]
    side = "buy" if buy else "sell"
    px = float(entry["open"] if check == "open" else entry["high" if buy else "low"])
    n = min(abs(q), math.floor(b.at[start, side]), math.floor(100 / px))
    if check == "adverse":
        n = min(n, math.floor(entry[side]))
    if not n:
        return r
    r.update(filled=n, notional=n * px)
    left = n
    exits = b.loc[end : end + 5 * 3600 - 60]
    forced = d.get("terminal")
    r["forced_exit"] = False
    if forced is not None and len(forced) and at < forced.index[0] < end:
        exits = forced
        r["forced_exit"] = True
    for xt, bar in exits.iterrows():
        size = left if check == "open" else min(left, math.floor(bar["sell" if buy else "buy"]))
        if not size:
            continue
        price = bar["open"] if check == "open" else bar["low" if buy else "high"]
        flow = d["funding"].loc[at + 1 : xt]
        gap = np.diff(np.r_[at, flow.index, xt]).max()
        if gap > 12 * 3600 or flow.mark.isna().any():
            r["funding_gap"] = True
        v = cash(direction * size, px, price, (flow.rate * flow.mark).dropna())
        for k in ("net", "funding", "fees"):
            r[k] += v[k]
        r["stress"] += v["stressed"]
        left -= size
        if not left:
            break
    r["residual"] = left
    if left:
        # A delisting or missing exit creates an unresolved holding. Keep it explicit.
        r["unpriced"] = left
    return r


def analyze(root):

    data = build(root)

    @functools.cache
    def price(c, t, q, check):
        return leg(data[c], t, q, check)

    rows = []
    summaries = []
    for weekday, freq in (("Monday", "W-MON"), ("Wednesday", "W-WED")):
        dates = pd.date_range("2023-01-01", "2025-12-24", freq=freq, tz="UTC")
        for day in dates:
            t = int(day.timestamp())
            for name, selection in scores(data, t).items():
                for c, q in selection.items():
                    if not q:
                        continue
                    for check in ("open", "adverse"):
                        rows.append(
                            dict(
                                weekday=weekday,
                                clock=t,
                                coin=c,
                                strategy=name,
                                check=check,
                                target=q,
                                **price(c, t, q, check),
                            )
                        )
        for year in (2023, 2024, 2025, "all"):
            days = [int(d.timestamp()) for d in dates if year == "all" or d.year == year]
            f = pd.DataFrame(rows)
            f = f[(f.weekday == weekday) & f.clock.isin(days)]
            for (name, check), g in f.groupby(["strategy", "check"]):
                daily = g.groupby("clock").stress.sum().reindex(days, fill_value=0)
                by = g.groupby("coin").stress.sum()
                n = len(days)
                rng = np.random.default_rng(824)
                start = rng.integers(n - 2, size=(5000, math.ceil(n / 3)))
                idx = (start[:, :, None] + np.arange(3)).reshape(5000, -1)[:, :n]
                summaries.append(
                    {
                        "weekday": weekday,
                        "year": year,
                        "strategy": name,
                        "check": check,
                        "weeks": n,
                        "active_weeks": g.loc[g.filled > 0, "clock"].nunique(),
                        "net": g.net.sum(),
                        "stress": g.stress.sum(),
                        "funding": g.funding.sum(),
                        "fees": g.fees.sum(),
                        "top": by.idxmax(),
                        "ex_top": by.sum() - by.max(),
                        "unpriced": int(g.unpriced.sum()),
                        "funding_gaps": int(g.funding_gap.sum()),
                        "ci": np.quantile(daily.values[idx].mean(1), [0.025, 0.975]).tolist(),
                    }
                )
    pd.DataFrame(rows).to_csv(root / "transfer-orders.csv", index=False)
    (root / "transfer.json").write_text(json.dumps(summaries, indent=2) + "\n")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=["fetch", "score"])
    p.add_argument("--out", type=Path, default=Path("output/cross-market/portability"))
    a = p.parse_args()
    (fetch if a.action == "fetch" else analyze)(a.out)
