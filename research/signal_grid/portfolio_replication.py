"""Confirm the locked ensemble cohort on actual venue trades and disjoint assets."""

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd
import requests
from panel_data import store_frame
from perps_portability import BASE
from quarterly_carry import archive

from . import perps
from .checks import simultaneous
from .context import DVOL
from .data import EXTRA, PERPS, ROOT, stamp, summarize_minutes
from .ensembles import portfolios
from .forecasts import forecasts
from .liquidation import reconcile, source, terminal_inputs


def collect():
    dest = ROOT / "november-panel"
    dest.mkdir(parents=True, exist_ok=True)

    def one(c):
        name = c + "USDT"
        for date in pd.date_range("2026-11-01", "2026-11-25"):
            day = str(date.date())
            path = dest / c / (day + ".parquet")
            if path.exists():
                continue
            url = f"{BASE}/futures/um/daily/klines/{name}/1m/{name}-1m-{day}.zip"
            g = archive(
                dest,
                url,
                [0, 1, 2, 3, 4, 5, 7, 8, 9, 10],
                [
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
                ],
            )
            if len(g) != 1440 or g.ts.duplicated().any():
                raise ValueError(url)
            store_frame(summarize_minutes(g).reset_index(), path)

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(one, PERPS))
    resp = requests.get(
        DVOL,
        params={
            "currency": "BTC",
            "resolution": "1D",
            "start_timestamp": 1000 * stamp("2026-11-01"),
            "end_timestamp": 1000 * stamp("2026-11-26") - 1,
        },
        timeout=30,
    )
    resp.raise_for_status()
    data = resp.json()["result"]
    g = pd.DataFrame(data["data"], columns=["day", "open", "high", "low", "iv"])
    g["day"] = g.day // 1000
    if data.get("continuation") or len(g) != 25:
        raise ValueError("Incomplete November DVOL")
    store_frame(g, dest / "BTC-iv.parquet")
    (dest / "volatility-source.json").write_text(
        json.dumps({"url": resp.url, "sha256": hashlib.sha256(resp.content).hexdigest()})
    )


def extended(core):
    data = {}
    for c in PERPS:
        g = pd.read_parquet(ROOT / "november-panel" / c).set_index("day").sort_index()
        rates = pd.read_parquet(
            Path("output/hedged-funding/funding") / (c + ".parquet")
        ).sort_values("ts")
        rates = rates[rates.ts.between(stamp("2026-11-01"), stamp("2026-11-26") - 1)]
        if np.diff(np.r_[stamp("2026-11-01"), rates.ts, stamp("2026-11-26")]).max() > 43200:
            raise ValueError("Incomplete November venue funding " + c)
        g["rate"] = rates.groupby(rates.ts // 86400 * 86400).rate.sum().reindex(g.index)
        if g.rate.isna().any():
            raise ValueError("Missing daily rate " + c)
        data[c] = g
    idx = np.arange(stamp("2026-11-01"), stamp("2026-11-27"), 86400)
    return {
        k: pd.concat([v, pd.DataFrame({c: g[k] for c, g in data.items()}).reindex(idx)])
        for k, v in core.items()
        if k in data[PERPS[0]]
    }


def targets(core, panel, btc, iv, names):
    btc = btc.reindex(panel["close"].index)
    ok = panel["minutes"].eq(1440)
    p = np.log(panel["close"].where(ok))
    delta = p.diff(7)
    flow = (2 * panel["buy"] / panel["notional"] - 1).where(ok).rolling(7).mean()
    shock = pd.DataFrame(
        np.broadcast_to(iv.reindex(p.index).diff(3).to_numpy()[:, None], p.shape),
        index=p.index,
        columns=p.columns,
    )
    rank = delta.sub(delta.mean(axis=1), axis=0).rank(axis=1, pct=True)
    raw = {
        "trend": p.diff(56),
        "reversal": -p.diff(28).sub(np.log(btc).diff(28), axis=0),
        "carry": -panel["rate"].rolling(14).sum(),
        "iv": shock,
        "flow": flow,
        "divergence": rank - flow.rank(axis=1, pct=True),
    }
    sleeves = {
        n: perps.weights(
            x.where(ok).shift(),
            "balanced" if n in ("carry", "flow", "divergence") else "directional",
            1,
        )
        for n, x in raw.items()
    }
    ml = forecasts(core, panel, btc)
    sleeves["learned"] = (
        sum(perps.weights(ml[f"{m}_total_7d_0bp"], "directional", 1) for m in ("ridge", "boost"))
        / 2
    )
    return portfolios(sleeves, panel["close"], names)


def evaluate():
    names = json.loads(Path(__file__).with_name("selection.json").read_text())["portfolio"][
        "november"
    ]
    core = perps.panel()
    iv = pd.read_parquet(ROOT / "context" / "BTC-iv.parquet").set_index("day").iv
    nov = extended(core)
    extended_iv = pd.concat(
        [iv, pd.read_parquet(ROOT / "november-panel" / "BTC-iv.parquet").set_index("day").iv]
    )
    extra = perps.panel(EXTRA, first="2022-10-01")
    weights = targets(core, extra, core["close"].BTC.where(core["minutes"].BTC.eq(1440)), iv, names)
    nov_weights = targets(
        core, nov, nov["close"].BTC.where(nov["minutes"].BTC.eq(1440)), extended_iv, names
    )
    # Asset identities and the training clock are fixed in every transfer.
    windows = []
    for y, end in ((2024, "2024-12-31"), (2025, "2025-12-31"), (2026, "2026-10-31")):
        dates = (f"{y}-01-01", end)
        f = perps.feeds(extra, dates, EXTRA, np.ones(len(EXTRA)))
        f["beta"] = perps.feeds(core, dates)["beta"]
        windows.append(
            (str(y), weights, f, terminal_inputs("binance", EXTRA, stamp(end) + 86400), EXTRA)
        )
    dates = ("2026-11-01", "2026-11-26")
    f, _ = perps.transfer_feed(nov, dates)
    market = (
        [source(c, stamp("2026-11-27")) for c in PERPS],
        [
            pd.read_parquet(ROOT / "november" / (c + "-funding.parquet"))
            .set_index("ts")
            .sort_index()
            for c in PERPS
        ],
    )
    windows.append(("november", nov_weights, f, market, PERPS))
    out = {}
    daily = {}
    by = {}
    market_by = {}
    for tag, ww, feed, m, coins in windows:
        daily[tag] = {}
        by[tag] = {}
        market_by[tag] = feed["beta"]
        rows = []
        for n in names:
            o = reconcile(
                perps.replay(ww[n].loc[feed["idx"], list(coins)].to_numpy(), feed), feed, m
            )
            pnl = o["stress"].sum(axis=1)
            daily[tag][n] = pnl
            by[tag][n] = o["stress"].sum(axis=0)
            rows.append(
                {
                    "rule": n,
                    **perps.summary(o, coins),
                    "held_funding_gaps": int(((abs(o["q"]) > 1e-8) & feed.get("gap", False)).sum()),
                    "late_funding_unverified": o["late_funding_unverified"],
                    "first": float(pnl[: len(pnl) // 2].sum()),
                    "second": float(pnl[len(pnl) // 2 :].sum()),
                    "binance_funding_substituted": tag == "november"
                    and any(part in n for part in ("carry", "learned")),
                }
            )
        daily_df = pd.DataFrame(daily[tag], index=feed["idx"]).rename_axis("utc_day")
        daily_df.to_csv(ROOT / f"portfolio-confirm-{tag}-daily.csv")
        lo = simultaneous(daily[tag], 7)
        x = feed["beta"]
        blo = simultaneous(
            {n: v - np.cov(v, x)[0, 1] / x.var(ddof=1) * x for n, v in daily[tag].items()}, 7
        )
        for row in rows:
            row.update(daily_lower=lo[row["rule"]], beta_lower=blo[row["rule"]])
        out[tag] = rows
    tags = ["2024", "2025", "2026"]
    series = {n: np.concatenate([daily[t][n] for t in tags]) for n in names}
    x = np.concatenate([market_by[t] for t in tags])
    lo = simultaneous(series, 7)
    blo = simultaneous(
        {n: v - np.cov(v, x)[0, 1] / x.var(ddof=1) * x for n, v in series.items()}, 7
    )
    out["disjoint"] = []
    for n, pnl in series.items():
        asset = sum(by[t][n] for t in tags)
        equity = np.r_[0, pnl.cumsum()]
        out["disjoint"].append(
            {
                "rule": n,
                "stress": pnl.sum(),
                "ex_best": asset.sum() - asset.max(),
                "by_asset": dict(zip(EXTRA, asset, strict=True)),
                "daily_lower": lo[n],
                "beta_lower": blo[n],
                "drawdown": (np.maximum.accumulate(equity) - equity).max(),
            }
        )
    (ROOT / "portfolio-confirm-results.json").write_text(json.dumps(out, indent=2) + "\n")
