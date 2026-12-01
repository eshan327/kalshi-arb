"""Simulate a cash-funded quarterly spot long and matched perpetual short."""

import argparse
import hashlib
import io
import json
import math
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd
from hedged_funding import PRODUCTS, iso
from hedged_funding import get as spot_get
from panel_data import store_frame
from perps_portability import BASE, get

from data.kalshi_perps import get_perps, get_perps_pages

DAY = 86400
ASSETS = ("BTC", "ETH")


def archive(root, url, cols, names):
    file = root / "source" / (url.removeprefix(BASE + "/").replace("/", "_") + ".parquet")
    if file.exists():
        return pd.read_parquet(file)
    body = get(url)
    if body is None:
        raise ValueError("Missing archive " + url)
    digest = hashlib.sha256(body).hexdigest()
    chk = get(url + ".CHECKSUM")
    if not chk or digest != chk.decode().split()[0]:
        raise ValueError("Bad digest " + url)
    with zipfile.ZipFile(io.BytesIO(body)) as z, z.open(z.namelist()[0]) as raw:
        g = (
            pd.read_csv(raw, header=None, usecols=cols)
            .apply(pd.to_numeric, errors="coerce")
            .dropna()
        )
    g.columns = names
    g["ts"] = (g.ts // np.where(g.ts > 10**14, 1000000, 1000)).astype("int64")
    store_frame(g, file)
    file.with_suffix(".json").write_text(
        json.dumps({"source": url, "sha256": digest, "rows": len(g)})
    )
    return g


def bn_history(root, coin):
    symbol = coin + "USDT"

    def monthly(month):
        f = archive(
            root,
            f"{BASE}/futures/um/monthly/fundingRate/{symbol}/{symbol}-fundingRate-{month}.zip",
            [0, 2],
            ["ts", "rate"],
        )
        m = archive(
            root,
            f"{BASE}/futures/um/monthly/markPriceKlines/{symbol}/1h/{symbol}-1h-{month}.zip",
            [0, 1, 2],
            ["ts", "mark", "high"],
        )
        return f, m

    with ThreadPoolExecutor(6) as pool:
        pairs = list(pool.map(monthly, pd.period_range("2022-12", "2026-10", freq="M").astype(str)))
    fund, mark = [
        pd.concat(frames).set_index("ts").sort_index() for frames in zip(*pairs, strict=True)
    ]
    marks = mark.mark.reindex(fund.index, method="ffill", tolerance=60)
    for day in (
        pd.to_datetime(marks.index[marks.isna()], unit="s", utc=True).strftime("%Y-%m-%d").unique()
    ):
        url = f"{BASE}/futures/um/daily/markPriceKlines/{symbol}/1m/{symbol}-1m-{day}.zip"
        extra = archive(root, url, [0, 1], ["ts", "mark"]).set_index("ts")
        marks = marks.fillna(extra.mark.reindex(marks.index, method="ffill", tolerance=60))
    return fund.assign(mark=marks), mark.high


def bn_book(root, coin, t):
    sym = coin + "USDT"
    day = iso(t)[:10]
    bars = []
    for path in ("spot", "futures/um"):
        url = f"{BASE}/{path}/daily/klines/{sym}/1m/{sym}-1m-{day}.zip"
        frame = archive(
            root, url, [0, 2, 3, 4, 5, 9], ["ts", "high", "low", "close", "volume", "buy"]
        ).set_index("ts")
        bars.append(frame)
    spot, perp = bars
    s = spot.loc[t]
    f = perp.loc[t]
    return {
        "prior": spot.at[t - 60, "close"],
        "spot_buy": s.high,
        "spot_sell": s.low,
        "spot_buysize": s.buy,
        "spot_sellsize": s.volume - s.buy,
        "perp_buy": f.high,
        "perp_sell": f.low,
        "perp_buysize": f.buy,
        "perp_sellsize": f.volume - f.buy,
    }


def kalshi_book(root, coin, t, size):
    dst = root / f"{coin}-{t}.json"
    if dst.exists():
        return json.loads(dst.read_text())
    resp = spot_get(
        f"{PRODUCTS}/{coin}-USD/candles",
        params={"start": iso(t - 60), "end": iso(t + 60), "granularity": 60},
    )
    resp.raise_for_status()
    spot = {x[0]: x for x in resp.json()}
    f = get_perps(
        f"/markets/KX{coin}PERP/candlesticks", start_ts=t, end_ts=t + 60, period_interval=1
    )["candlesticks"]
    bar = next((v for v in f if v["end_period_ts"] == t + 60), {})
    raw = get_perps_pages(
        "/trades", "trades", ticker="KX" + coin + "PERP", min_ts=t - 1, max_ts=t + 60
    )
    trade = [
        r
        for r in raw
        if t <= pd.Timestamp(r["created_time"]).timestamp() < t + 60 and not r.get("is_block_trade")
    ]
    if t not in spot or t - 60 not in spot or not bar:
        return None
    s = spot[t]
    data = {
        "prior": spot[t - 60][4],
        "spot_buy": s[2],
        "spot_sell": s[1],
        "spot_buysize": s[5],
        "spot_sellsize": s[5],
    }
    for side, code, field, extreme in (("buy", "bid", "ask", max), ("sell", "ask", "bid", min)):
        rows = [r for r in trade if r["taker_side"] == code]
        quote = (bar.get(field) or {}).get("high" if side == "buy" else "low")
        data["perp_" + side] = (
            extreme([float(quote)] + [float(r["price"]) for r in rows]) / size
            if quote is not None
            else None
        )
        data["perp_" + side + "size"] = sum(int(float(r["count"])) for r in rows) * size
    dst.write_text(json.dumps(data))
    return data


def evaluate(venue, c, t, e, opening, closing, fund, high, lot, spot_fee):
    record = {
        "venue": venue,
        "coin": c,
        "entry": t,
        "exit": e,
        "hold_days": (e - t) / DAY,
        "complete": False,
    }
    if not opening or not closing:
        return dict(**record, status="missing_book")
    trail = fund.loc[t - 3600 - 28 * DAY + 1 : t - 3600]
    flow = fund.loc[t + 1 : e]

    def covered(part, start, end):
        return len(part) > 0 and np.diff(np.r_[start, part.index, end]).max() <= 12 * 3600

    known = (
        covered(trail, t - 3600 - 28 * DAY, t - 3600)
        and trail.index[-1] - trail.index[0] >= 27 * DAY
    )
    horizon = (e - t) / DAY
    hurdle = 2 * (spot_fee + 0.0012 + 0.001) + 0.04 * 1.5 * horizon / 365
    record["gate"] = bool(known and trail.rate.sum() * horizon / 28 > hurdle)
    record["projected_rate"] = float(trail.rate.sum() * horizon / 28) if known else None
    if not covered(flow, t, e) or flow.mark.isna().any():
        return dict(**record, status="missing_funding")
    planned = lot * math.floor(1000 / (opening["prior"] * lot))
    if not all(v and v > 0 for v in (opening["perp_sell"], closing["perp_buy"])):
        return dict(**record, status="missing_price")
    q = lot * math.floor(min(planned, 1000 / opening["spot_buy"]) / lot + 1e-9)
    record.update(
        quantity=q,
        entry_spot_capacity=opening["spot_buysize"],
        entry_perp_capacity=opening["perp_sellsize"],
        exit_spot_capacity=closing["spot_sellsize"],
        exit_perp_capacity=closing["perp_buysize"],
    )

    def executable(target, capacity):
        return lot * math.floor(min(target, capacity) / lot + 1e-9)

    spot_q = executable(q, opening["spot_buysize"])
    perp_q = executable(q, opening["perp_sellsize"])
    spot_out = executable(spot_q, closing["spot_sellsize"])
    perp_out = executable(perp_q, closing["perp_buysize"])
    complete = q > 0 and all(abs(v - q) < 1e-8 for v in (spot_q, perp_q, spot_out, perp_out))
    s0, s1 = spot_q * opening["spot_buy"], spot_out * closing["spot_sell"]
    p0, p1 = perp_q * opening["perp_sell"], perp_out * closing["perp_buy"]
    remaining_spot = spot_q - spot_out
    remaining_perp = perp_q - perp_out
    # Mark any residual at the adverse exit extreme and expose it as outstanding.
    basis = (
        s1
        - s0
        + p0
        - p1
        + remaining_spot * closing["spot_sell"]
        - remaining_perp * closing["perp_buy"]
    )
    funding = float((flow.rate * flow.mark).sum()) * perp_q
    fee = spot_fee * (s0 + s1) + 0.0012 * (p0 + p1)
    slip = 0.0005 * (s0 + s1 + p0 + p1)
    capital = 0.04 * (s0 + 0.5 * perp_q * opening["spot_buy"]) * horizon / 365
    record.update(
        complete=complete,
        status="paired" if complete else "insufficient_pair_capacity",
        spot_qty=spot_q,
        perp_qty=perp_q,
        residual_spot=remaining_spot,
        residual_perp=remaining_perp,
        spot0=s0,
        spot1=s1,
        perp0=p0,
        perp1=p1,
        funding=funding,
        basis=basis,
        fees=fee,
        slippage=slip,
        capital_charge=capital,
        net=basis + funding - fee,
        stress=basis + funding - fee - slip - capital,
    )
    if high is not None and complete:
        h = high.loc[t : e - 3600]
        if len(h):
            running = (flow.rate * flow.mark).cumsum().reindex(h.index, method="ffill").fillna(0)
            # Hourly high is adverse to a short. Use funding already credited by the hour open.
            equity = 0.5 * s0 + p0 - q * h + q * running
            record["min_collateral_fraction"] = float((equity / (q * h)).min())
    return record


def run(root, base):
    root.mkdir(exist_ok=True, parents=True)
    univ = json.loads((base / "universe.json").read_text())
    rows = []
    for c in ASSETS:
        for venue in ("Binance", "Kalshi"):
            m = univ[c]
            size = float(m["size"])
            if venue == "Binance":
                f, h = bn_history(root, c)
                lot = 0.001
                cost = 0.001
                starts = pd.date_range("2023-01-01", "2026-07-01", freq="QS", tz="UTC")
            else:
                launch = base.parent / "perps-momentum/launch/carry/funding" / f"{c}.parquet"
                f = (
                    pd.concat(
                        [
                            pd.read_parquet(launch),
                            pd.read_parquet(base / "funding" / f"{c}.parquet"),
                        ]
                    )
                    .drop_duplicates("ts", keep="last")
                    .set_index("ts")
                    .sort_index()
                )
                f["mark"] /= size
                h = None
                lot = size
                cost = 0.006
                starts = [pd.Timestamp("2026-07-01", tz="UTC")]
            for d in starts:
                t = int(d.timestamp()) + 360
                e = int((d + pd.DateOffset(months=3)).timestamp()) + 360
                b0, b1 = [
                    bn_book(root, c, v) if venue == "Binance" else kalshi_book(root, c, v, size)
                    for v in (t, e)
                ]
                rows.append(evaluate(venue, c, t, e, b0, b1, f, h, lot, cost))
    ledger = pd.DataFrame(rows)
    out = root.parent
    ledger.to_csv(out / "quarterly-carry-orders.csv", index=False)
    summary = []
    for venue, g in ledger.groupby("venue"):
        for label, cohort in g.groupby(
            np.where(
                g.entry < int(pd.Timestamp("2026-01-01", tz="UTC").timestamp()), "2023-25", "2026"
            )
        ):
            for name, rows in (("always", cohort), ("gate", cohort[cohort.gate.fillna(False)])):
                paired = rows[rows.complete]
                quarterly = paired.groupby("entry").stress.sum()
                summary.append(
                    {
                        "venue": venue,
                        "period": label,
                        "strategy": name,
                        "eligible_asset_quarters": len(cohort),
                        "targeted": len(rows),
                        "paired": len(paired),
                        "incomplete": int((~rows.complete).sum()),
                        "after_fees": float(paired.net.sum()),
                        "stress": float(paired.stress.sum()),
                        "funding": float(paired.funding.sum()),
                        "capital_charge": float(paired.capital_charge.sum()),
                        "positive_quarters": int((quarterly > 0).sum()),
                        "active_quarters": len(quarterly),
                        "all_priced_stress": float(rows.stress.sum()),
                        "unpriced": int(rows.stress.isna().sum()),
                        "residual_spot_units": float(rows.residual_spot.sum()),
                        "residual_perp_units": float(rows.residual_perp.sum()),
                        "collateral_below_5pct": int((paired.min_collateral_fraction < 0.05).sum())
                        if venue == "Binance"
                        else None,
                    }
                )
    (out / "quarterly-carry.json").write_text(json.dumps(summary, indent=2) + "\n")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, default=Path("output/cross-market/quarterly"))
    p.add_argument("--base", type=Path, default=Path("output/hedged-funding"))
    a = p.parse_args()
    run(a.out, a.base)
