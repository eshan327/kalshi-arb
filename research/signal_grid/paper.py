"""Prospective, read-only paper books for the five frozen ensemble finalists."""

import hashlib
import io
import json
import os
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd
import requests
from momentum_depth import sweep
from panel_data import epoch
from perps_portability import BASE
from perps_portability import get as official_archive
from quarterly_carry import archive

from data.kalshi_perps import get_perps, get_perps_pages

from .context import DVOL
from .data import PERPS, ROOT, stamp
from .ensembles import portfolios
from .liquidation import reconcile, source
from .perps import DAY, detail, panel, replay, transfer_feed, weights
from .portfolio_replication import extended

FIRST = stamp("2026-11-28") + 60
LIQUIDATE = stamp("2026-12-26") + 60
DIRECTORY = ROOT / "paper"
FEE = 0.0012
STRESS = 0.0005


def policies():
    return json.loads(Path(__file__).with_name("selection.json").read_text())["portfolio"]["paper"]


def finalist_targets(close, rate, iv):
    momentum = np.log(close).diff(56)
    vol = pd.DataFrame(
        np.broadcast_to(iv.reindex(close.index).diff(3).to_numpy()[:, None], close.shape),
        index=close.index,
        columns=close.columns,
    )
    sleeves = {
        "trend": weights(momentum.shift(), "directional", 1),
        "carry": weights((-rate.rolling(14).sum()).shift(), "balanced", 1),
        "iv": weights(vol.where(close.notna()).shift(), "directional", 1),
    }
    return {n: w.shift() for n, w in portfolios(sleeves, close, policies()).items()}


def feasibility():
    d = extended(panel())
    iv = (
        pd.concat(
            [
                pd.read_parquet(ROOT / base / "BTC-iv.parquet")
                for base in ("context", "november-panel")
            ]
        )
        .set_index("day")
        .iv
    )
    targets = finalist_targets(d["close"].where(d["minutes"].eq(1440)), d["rate"], iv)
    f, _ = transfer_feed(d, ("2026-11-01", "2026-11-26"))
    sizes = json.loads(Path("output/hedged-funding/universe.json").read_text())
    f["sizing"] = (
        d["close"]
        .shift(2)
        .loc[f["idx"], list(PERPS)]
        .mul([float(sizes[c]["size"]) for c in PERPS])
        .to_numpy()
    )
    market = (
        [source(c, stamp("2026-11-27")) for c in PERPS],
        [
            pd.read_parquet(ROOT / "november" / (c + "-funding.parquet"))
            .set_index("ts")
            .sort_index()
            for c in PERPS
        ],
    )
    rows = {}
    daily = {}
    for n, w in targets.items():
        o = reconcile(replay(w.loc[f["idx"], list(PERPS)].to_numpy(), f), f, market)
        rows[n] = detail(n, "paper-clock", o, f)
        daily[n] = o["stress"].sum(axis=1)
        pd.DataFrame(o["late_fills"]).to_csv(ROOT / f"perps-paper-clock-{n}-late.csv", index=False)
    from .checks import simultaneous

    limits = simultaneous(daily, 7)
    for n, row in rows.items():
        row["simultaneous_daily_lower"] = limits[n]
    (ROOT / "paper-clock-results.json").write_text(json.dumps(rows, indent=2) + "\n")


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".pending")
    with tmp.open("w") as f:
        json.dump(data, f, sort_keys=True, allow_nan=False)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(path)


def daily_rates(coin, start, stop):
    raw = []
    for left in range(int(start), int(stop) + 1, 14 * DAY):
        raw.extend(
            get_perps(
                "/funding_rates/historical",
                ticker="KX" + coin + "PERP",
                start_ts=left,
                end_ts=min(left + 14 * DAY - 1, int(stop)),
            )["funding_rates"]
        )
    rows = sorted(
        (epoch(v["funding_time"]), float(v["funding_rate"]), float(v["mark_price"]))
        for v in raw
        if start <= epoch(v["funding_time"]) <= stop
    )
    if (
        len({v[0] for v in rows}) != len(rows)
        or np.diff(np.r_[start, [v[0] for v in rows], stop]).max() > 43200
    ):
        raise ValueError("Incomplete posted funding for " + coin)
    return rows


def tape_close(c, day, *, cache=None):
    dest = (DIRECTORY / "reference" if cache is None else cache) / c / (day + ".json")
    if dest.exists():
        return json.loads(dest.read_text())["close"]
    sym = c + "USDT"
    url = f"{BASE}/futures/um/daily/aggTrades/{sym}/{sym}-aggTrades-{day}.zip"
    body = official_archive(url)
    checksum = official_archive(url + ".CHECKSUM") if body is not None else None
    if not checksum:
        raise ValueError("Aggregate tape is not yet published: " + url)
    digest = hashlib.sha256(body).hexdigest()
    if digest != checksum.decode().split()[0]:
        raise ValueError("Invalid aggregate tape checksum: " + url)
    end = (stamp(day) + DAY) * 1000
    last = None
    with zipfile.ZipFile(io.BytesIO(body)) as z, z.open(z.namelist()[0]) as source:
        for chunk in pd.read_csv(source, usecols=[0, 1, 5], header=None, chunksize=100_000):
            chunk.columns = ["id", "price", "at"]
            chunk = chunk.apply(pd.to_numeric, errors="coerce").dropna()
            chunk = chunk[chunk["at"].between(end - DAY * 1000, end - 1)]
            if len(chunk):
                row = chunk.iloc[-1]
                candidate = (int(row["at"]), int(row["id"]), float(row["price"]))
                if last is None or candidate > last:
                    last = candidate
    if last is None or end - last[0] > 60000:
        raise ValueError("Missing terminal-minute print for " + sym + " " + day)
    save(
        dest,
        {
            "source": url,
            "sha256": digest,
            "last_trade_ms": last[0],
            "last_id": last[1],
            "close": last[2],
        },
    )
    return last[2]


def published_close(c, day, *, cache=None):
    sym = c + "USDT"

    def kline(date):
        return archive(
            ROOT / "reference" if cache is None else cache,
            f"{BASE}/futures/um/daily/klines/{sym}/1d/{sym}-1d-{date}.zip",
            [0, 4],
            ["ts", "close"],
        )

    try:
        row = kline(day)
    except ValueError as err:
        if not str(err).startswith("Missing archive "):
            raise
        # Verify the same contract's last-trade convention on a completed day.
        check = "2026-11-25"
        if not np.isclose(tape_close(c, check, cache=cache), kline(check).close.iloc[0], rtol=1e-10):
            raise ValueError("Tape/close mismatch for " + sym) from err
        return tape_close(c, day, cache=cache)
    if len(row) != 1 or row.ts.iloc[0] != stamp(day):
        raise ValueError("Missing or duplicate close " + sym + " " + day)
    return float(row.close.iloc[0])


def decision(arrival):
    t = arrival - 60
    # Inputs for a midnight decision end at the close of t-2 days.
    last = t - 2 * DAY
    meta = json.loads(Path("output/hedged-funding/universe.json").read_text())

    def inputs(c):
        prices = {}
        rates = {}
        for file in sorted((ROOT / "perps" / c).glob("*.parquet")):
            if file.stem < "2026-06":
                continue
            g = pd.read_parquet(file).set_index("day")
            prices.update(g.close.where(g.minutes.eq(1440)).to_dict())
            rates.update(g.rate.to_dict())
        for date in pd.date_range("2026-11-01", pd.Timestamp(last, unit="s")):
            day = str(date.date())
            prices[stamp(day)] = published_close(c, day)
        posted = daily_rates(c, stamp("2026-11-01"), last + DAY - 1)
        rdf = pd.DataFrame(posted, columns=["ts", "rate", "mark"])
        rates.update(rdf.groupby(rdf.ts // DAY * DAY).rate.sum().to_dict())
        return c, (prices, rates)

    with ThreadPoolExecutor(5) as pool:
        inputs_by_coin = dict(pool.map(inputs, PERPS))
    idx = np.arange(stamp("2026-06-01"), t + 1, DAY)
    close, rate = [
        pd.DataFrame({c: v[i] for c, v in inputs_by_coin.items()}).reindex(idx) for i in (0, 1)
    ]
    r = requests.get(
        DVOL,
        params={
            "currency": "BTC",
            "resolution": "1D",
            "start_timestamp": 1000 * idx[0],
            "end_timestamp": 1000 * (last + DAY) - 1,
        },
        timeout=30,
    )
    r.raise_for_status()
    raw = r.json()["result"]
    if raw.get("continuation"):
        raise ValueError("Incomplete volatility history")
    iv = pd.Series({int(row[0]) // 1000: float(row[4]) for row in raw["data"]}).reindex(idx)
    if (
        close.loc[last - 116 * DAY : last].isna().any().any()
        or rate.loc[last - 14 * DAY : last].isna().any().any()
        or iv.loc[last - 65 * DAY : last].isna().any()
    ):
        raise ValueError("Required lagged inputs missing")
    w = finalist_targets(close, rate, iv)
    hashed = hashlib.sha256(pd.concat([close, rate, iv], axis=1).to_csv().encode()).hexdigest()
    target = {
        n: {
            c: int(1000 * w[n].at[t, c] / (close.at[last, c] * float(meta[c]["size"])))
            for c in PERPS
        }
        for n in policies()
    }
    return {
        "recorded": time.time(),
        "arrival": arrival,
        "last_input_day": int(last),
        "inputs_sha256": hashed,
        "reference_close": close.loc[last].to_dict(),
        "target": target,
    }


def depth(c):
    requested = time.time()
    book = get_perps(f"/markets/KX{c}PERP/orderbook", depth=100)["orderbook"]
    return c, {
        "requested": requested,
        "received": time.time(),
        "bids": book["bids"],
        "asks": book["asks"],
    }


def execution(delta, book, trades, arrival):
    if not delta or not book or not arrival <= book["requested"] <= book["received"] <= arrival + 5:
        return 0, None
    buy = delta > 0
    bids = [float(p) for p, q in book["bids"] if float(p) > 0 and float(q) >= 1]
    asks = [float(p) for p, q in book["asks"] if float(p) > 0 and float(q) >= 1]
    if not bids or not asks or max(bids) > min(asks):
        return 0, None
    levels = sorted(
        [
            (float(p), int(float(q)))
            for p, q in book["asks" if buy else "bids"]
            if float(p) > 0 and float(q) >= 1
        ],
        reverse=not buy,
    )
    hits = [
        (px, qty)
        for at, side, px, qty in trades
        if px > 0
        and qty >= 1
        and book["received"] <= at < book["received"] + 60
        and side == ("bid" if buy else "ask")
    ]
    lots = min(abs(delta), sum(q for _, q in hits), sum(q for _, q in levels))
    if not lots:
        return 0, None
    displayed = sweep(levels, lots)["vwap"]
    adverse = (max if buy else min)([displayed, *[px for px, _ in hits]])
    return (lots if buy else -lots), adverse


def status():
    days = sorted(DIRECTORY.glob("*/ledger.json"))
    pending = sorted(
        p.parent.name
        for p in DIRECTORY.glob("*/decision.json")
        if not p.with_name("ledger.json").exists()
    )
    return {
        "completed_days": len(days),
        "pending": pending,
        "latest": json.loads(days[-1].read_text()) if days else None,
        "liquidation": LIQUIDATE,
    }


def wait(until):
    while time.time() < until:
        time.sleep(min(30, max(0.01, until - time.time())))


def run():
    import fcntl

    DIRECTORY.mkdir(parents=True, exist_ok=True)
    with (DIRECTORY / "worker.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        arrival = FIRST
        previous = {}
        while True:
            folder = DIRECTORY / str(pd.Timestamp(arrival, unit="s").date())
            dpath, bpath, tpath, lpath = [
                folder / (name + ".json")
                for name in ("decision", "depth", "transactions", "ledger")
            ]
            if not lpath.exists():
                first_seen = time.time()
                if not dpath.exists():
                    if arrival >= LIQUIDATE:
                        dec = {
                            "recorded": first_seen,
                            "arrival": arrival,
                            "target": {n: dict.fromkeys(PERPS, 0) for n in policies()},
                        }
                    elif first_seen >= arrival:
                        dec = {
                            "recorded": first_seen,
                            "arrival": arrival,
                            "status": "missed_decision",
                            "target": {},
                        }
                    else:
                        wait(arrival - DAY + 2 * 3600)
                        while time.time() < arrival:
                            try:
                                dec = decision(arrival)
                                break
                            except (ValueError, requests.RequestException, RuntimeError) as exc:
                                save(
                                    folder / "input-status.json",
                                    {"observed": time.time(), "error": str(exc)},
                                )
                                wait(min(arrival, time.time() + 300))
                        else:
                            dec = {
                                "recorded": time.time(),
                                "arrival": arrival,
                                "status": "missed_decision",
                                "target": {},
                            }
                        if dec["recorded"] >= arrival:
                            dec.update(status="missed_decision", target={})
                    save(dpath, dec)
                dec = json.loads(dpath.read_text())
                wait(arrival)
                if not bpath.exists():
                    books = {}
                    if dec["recorded"] < arrival and time.time() <= arrival + 5:

                        def observed(c):
                            try:
                                return depth(c)
                            except (
                                ValueError,
                                KeyError,
                                requests.RequestException,
                                RuntimeError,
                            ) as e:
                                return c, {"error": type(e).__name__}

                        with ThreadPoolExecutor(8) as pool:
                            books = dict(pool.map(observed, PERPS))
                    save(bpath, books)
                books = json.loads(bpath.read_text())
                wait(arrival + 70)
                if not tpath.exists():
                    ticks = (
                        get_perps_pages(
                            "/trades", "trades", min_ts=arrival - 1, max_ts=arrival + 66
                        )
                        if books
                        else []
                    )
                    tape = {c: [] for c in PERPS}
                    seen = set()
                    for tr in ticks:
                        c = (
                            tr.get("ticker", tr.get("market_ticker", ""))
                            .removeprefix("KX")
                            .removesuffix("PERP")
                        )
                        if (
                            c in tape
                            and not tr.get("is_block_trade")
                            and tr["trade_id"] not in seen
                        ):
                            seen.add(tr["trade_id"])
                            tape[c].append(
                                (
                                    pd.Timestamp(tr["created_time"]).timestamp(),
                                    tr["taker_side"],
                                    float(tr["price"]),
                                    int(float(tr["count"])),
                                )
                            )
                    save(tpath, tape)
                tape = json.loads(tpath.read_text())
                # Position changes occur after the midnight funding payment. Split any
                # intraminute event at the end of the simulated execution interval.
                now = arrival + 66
                rates = {
                    c: daily_rates(c, arrival - DAY + 66, now)
                    if any(
                        previous.get(n, {}).get("lots", {}).get(c, 0)
                        or dec["target"].get(n, {}).get(c, 0)
                        for n in policies()
                    )
                    else []
                    for c in PERPS
                }
                ledgers = {}
                for n in policies():
                    old = previous.get(n, {})
                    lots = dict(old.get("lots", dict.fromkeys(PERPS, 0)))
                    cash = old.get("cash", 0.0)
                    fees = funding = slip = 0.0
                    fills = {}
                    marks = {}
                    for c in PERPS:
                        want = dec["target"].get(n, lots)[c]
                        book = books.get(c, {})
                        if "received" not in book:
                            book = {}
                        qty, px = execution(want - lots[c], book, tape.get(c, []), arrival)
                        cut = book["received"] + 60 if book else now
                        accrued = -sum(
                            (lots[c] if ts <= cut else lots[c] + qty) * r * m
                            for ts, r, m in rates[c]
                            if arrival - DAY + 66 < ts <= now
                        )
                        funding += accrued
                        cash += accrued
                        if qty:
                            value = abs(qty) * px
                            fees += value * FEE
                            slip += value * STRESS
                            cash -= qty * px + value * (FEE + STRESS)
                            lots[c] += qty
                            fills[c] = [qty, px]
                        if lots[c] and book and book["bids"] and book["asks"]:
                            marks[c] = (
                                max(float(p) for p, _ in book["bids"])
                                + min(float(p) for p, _ in book["asks"])
                            ) / 2
                    equity = (
                        cash + sum(lots[c] * marks[c] for c in marks)
                        if all(not q or c in marks for c, q in lots.items())
                        else None
                    )
                    ledgers[n] = {
                        "lots": lots,
                        "cash": cash,
                        "marked_pnl": equity,
                        "marks": marks,
                        "funding": funding,
                        "fees": fees,
                        "stress_cost": slip,
                        "fills": fills,
                    }
                save(lpath, {"arrival": arrival, "received": time.time(), "books": ledgers})
            previous = json.loads(lpath.read_text())["books"]
            if arrival >= LIQUIDATE and all(not any(v["lots"].values()) for v in previous.values()):
                return
            arrival += DAY
