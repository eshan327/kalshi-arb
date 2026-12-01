"""Select weekly momentum on spot history and replay fixed integer portfolios on Kalshi Perps."""

import argparse
import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path
from threading import Lock

import numpy as np
import pandas as pd
import requests
from hedged_funding import PRODUCTS, iso
from panel_data import epoch, stamp, store_frame

from data.kalshi_perps import get_perps, get_perps_pages

FIRST = date(2026, 7, 7)
LAST = date(2026, 11, 26)
WINDOWS = [
    (date(2020, 1, 1), date(2022, 1, 1)),
    (date(2022, 1, 1), date(2024, 1, 1)),
    (date(2024, 1, 1), date(2026, 1, 1)),
]


def spot(root, carry):
    univ = json.loads((carry / "universe.json").read_text())
    lock = Lock()
    next_allowed = 0.0

    def one(coin):
        nonlocal next_allowed
        session = requests.Session()
        cursor = stamp(date(2019, 10, 1))
        end = stamp(LAST + timedelta(days=1))
        for lo in range(cursor, end, 12 * 86400):
            hi = min(end, lo + 12 * 86400)
            dest = root / "spot" / coin / f"{lo}.parquet"
            if dest.exists():
                continue
            for attempt in range(6):
                with lock:
                    time.sleep(max(0, next_allowed - time.monotonic()))
                    next_allowed = time.monotonic() + 0.16
                try:
                    r = session.get(
                        f"{PRODUCTS}/{coin}-USD/candles",
                        params={"start": iso(lo), "end": iso(hi), "granularity": 3600},
                        timeout=25,
                    )
                    if r.status_code in (429, 500, 502, 503, 504):
                        r.raise_for_status()
                    break
                except requests.RequestException:
                    if attempt == 5:
                        raise
                    time.sleep(2**attempt)
            r.raise_for_status()
            f = pd.DataFrame(
                r.json(), columns=["start", "low", "high", "open", "close", "volume"]
            )
            if len(f):
                f = f[f.start.between(lo, hi - 1)].copy()
                f["ts"] = (f.start + 3600).astype("int64")
                f = f[(f.ts % 86400).isin([0, 3600])][["ts", "close"]]
            else:
                f = pd.DataFrame(
                    {"ts": pd.Series(dtype="int64"), "close": pd.Series(dtype=float)}
                )
            store_frame(f, dest)
        print(coin, flush=True)

    with ThreadPoolExecutor(4) as pool:
        list(pool.map(one, [c for c, m in univ.items() if m["available"]]))


def spot_matrix(root):
    cols = []
    for path in sorted((root / "spot").iterdir()):
        f = pd.read_parquet(path).set_index("ts").close.sort_index().astype(float)
        if f.index.duplicated().any():
            raise ValueError(path)
        cols.append(f.rename(path.name))
    return pd.concat(cols, axis=1).sort_index()


def weights(momentum, mode):
    m = momentum.dropna().sort_index()
    if len(m) < 4:
        return m * 0
    if mode == "long":
        return pd.Series(400 / len(m), index=m.index)
    if mode == "trend":
        return 400 * np.sign(m) / len(m)
    m = m.sort_values(kind="stable")
    return pd.Series(
        [-100.0, -100.0, 100.0, 100.0], index=[*m.index[:2], *m.index[-2:]]
    )


def history(prices, lookback, mode, first, last):
    coins = prices.columns
    pos = pd.Series(0.0, index=coins)
    cash = 0.0
    curve = []
    turnover = 0.0
    for d in pd.date_range(first, last - timedelta(days=1)):
        t = stamp(d.date())
        m = prices.reindex([t, t - lookback * 86400])
        arrival = prices.reindex([t + 3600]).iloc[0]
        active = pos.abs() > 0
        if arrival[active].isna().any():
            # A missing print may delay rebalancing. Keep all open exposure and carry the last available mark.
            mark = prices.loc[: t + 3600].ffill().iloc[-1]
        else:
            mark = arrival
        final = d.date() == last - timedelta(days=1)
        if d.weekday() == 0 or final:
            mom = m.iloc[0] / m.iloc[1] - 1
            dollars = weights(mom, mode).reindex(coins, fill_value=0.0)
            target = (dollars / m.iloc[0]).fillna(0.0) if not final else pos * 0
            delta = (target - pos).where(arrival.notna(), 0.0)
            traded = float((delta.abs() * arrival).sum())
            turnover += traded
            cash -= float((delta * arrival).sum()) + traded * 0.0017
            pos += delta
        curve.append(cash + float((pos * mark).sum()))
    return {
        "net": curve[-1],
        "mean": curve[-1] / len(curve),
        "turnover": turnover,
        "drawdown": float(
            (np.maximum.accumulate(np.r_[0, curve]) - np.r_[0, curve]).max()
        ),
    }


def select(root):
    p = spot_matrix(root)
    trials = []
    for mode in ("trend", "relative"):
        for lookback in (7, 28, 84):
            scores = [history(p, lookback, mode, a, b) for a, b in WINDOWS]
            trials.append(
                {
                    "mode": mode,
                    "lookback": lookback,
                    "windows": scores,
                    "worst": min(x["mean"] for x in scores),
                    "total": sum(x["net"] for x in scores),
                }
            )
    win = max(trials, key=lambda v: (v["worst"], v["total"]))
    (root / "selection.json").write_text(
        json.dumps({"winner": win, "trials": trials}, indent=2) + "\n"
    )


def exchange_data(root, carry, first_day=FIRST, last_day=LAST):
    univ = json.loads((carry / "universe.json").read_text())
    first = stamp(first_day) - 86400
    end = stamp(last_day) + 86400
    for coin, m in univ.items():
        if not m["available"]:
            continue
        path = root / "exchange" / f"{coin}.parquet"
        if path.exists():
            continue
        out = []
        for lo in range(first, end, 21 * 86400):
            hi = min(end, lo + 21 * 86400)
            rows = get_perps(
                f"/markets/{m['ticker']}/candlesticks",
                start_ts=lo,
                end_ts=hi,
                period_interval=60,
            )["candlesticks"]
            for b in rows:
                t = b["end_period_ts"]
                if not lo < t <= hi:
                    continue
                a = (b.get("ask") or {}).get("close")
                v = (b.get("bid") or {}).get("close")
                if a is not None and v is not None and 0 < float(v) <= float(a):
                    out.append((t, float(v), float(a)))
        frame = pd.DataFrame(out, columns=["ts", "bid", "ask"])
        if frame.ts.duplicated().any():
            raise ValueError(coin)
        store_frame(frame, path)


def tape_fill(root, ticker, clock, delta, quote, window=60):

    path = root / "tape" / ticker / f"{clock}.json"
    if not path.exists():
        trades = get_perps_pages(
            "/trades", "trades", ticker=ticker, min_ts=clock - 1, max_ts=clock + 60
        )
        data = sorted(
            (
                pd.Timestamp(t["created_time"]).timestamp(),
                t["trade_id"],
                t["taker_side"],
                int(float(t["count"])),
                float(t["price"]),
            )
            for t in trades
            if clock <= pd.Timestamp(t["created_time"]).timestamp() < clock + 60
            and not t.get("is_block_trade")
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data))
    data = json.loads(path.read_text())
    buy = delta > 0
    left = abs(delta)
    spent = 0
    for ts, _, side, count, price in data:
        if ts >= clock + window:
            break
        if side != ("bid" if buy else "ask"):
            continue
        n = min(left, count)
        left -= n
        spent += n * (max(price, quote) if buy else min(price, quote))
        if not left:
            break
    done = abs(delta) - left
    return int(np.sign(delta) * done), spent / done if done else None


def gated_fill(root, ticker, clock, want, reference, confirm):
    gated, _ = tape_fill(root, ticker, clock, want, reference)
    if not gated:
        return 0, 0, None, None
    arrival = clock + 120
    path = root / "gated_quotes" / ticker / f"{arrival}.json"
    if not path.exists():
        raw = get_perps(
            f"/markets/{ticker}/candlesticks",
            start_ts=arrival - 60,
            end_ts=arrival,
            period_interval=1,
        )["candlesticks"]
        bar = next((r for r in raw if r["end_period_ts"] == arrival), {})
        values = [(bar.get(k) or {}).get("close") for k in ("bid", "ask")]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(values))
    bid, ask = json.loads(path.read_text())
    if bid is None or ask is None or not 0 < float(bid) <= float(ask):
        return gated, 0, None, None
    quote = float(ask if gated > 0 else bid)
    done, px = (
        tape_fill(root, ticker, arrival, gated, quote) if confirm else (gated, quote)
    )
    return gated, done, quote, px


def transfer(
    root, carry, window=60, first=FIRST, last=LAST, reference_root=None, causal=False
):
    reference_root = reference_root or root
    spec = json.loads((reference_root / "selection.json").read_text())["winner"]
    look = spec["lookback"]
    ref = spot_matrix(reference_root)
    univ = json.loads((carry / "universe.json").read_text())
    coins = list(ref.columns)
    frames = {
        c: pd.read_parquet(root / "exchange" / f"{c}.parquet").set_index("ts")
        for c in coins
    }
    funding = {c: pd.read_parquet(carry / "funding" / (c + ".parquet")) for c in coins}
    all_scores = {}
    strategies = (
        ("selected",) if causal or window != 60 else ("selected", "long", "inverse")
    )
    checks = (
        ("gated-quote", "gated-prints")
        if causal
        else (("quote", "prints") if window == 60 else ("prints15",))
    )
    for strat in strategies:
        for check in checks:
            pos = pd.Series(0, index=coins, dtype=int)
            cash = fee = extra = payments = 0.0
            prev = stamp(first)
            fills = []
            curve = []
            for day in pd.date_range(first, last):
                t = stamp(day.date())
                final = day.date() == last
                at = t + (23 if final else 1) * 3600
                for coin, q in pos[pos != 0].items():
                    f = funding[coin]
                    flow = f[f.ts.between(prev + 1, at)]
                    paid = -q * float((flow.rate * flow.mark).sum())
                    cash += paid
                    payments += paid
                prev = at
                if day.weekday() == 0 or final:
                    current = ref.reindex([t]).iloc[0]
                    past = ref.reindex([t - look * 86400]).iloc[0]
                    marks = {}
                    for coin, f in frames.items():
                        if t in f.index:
                            b, a = f.loc[t, ["bid", "ask"]]
                            mid = (b + a) / 2
                            if (a - b) / mid <= 0.01 and float(
                                univ[coin]["minimum"]
                            ) <= 1:
                                marks[coin] = mid
                    m = (current / past - 1).reindex(list(marks)).dropna()
                    w = weights(m, "long" if strat == "long" else spec["mode"])
                    if strat == "inverse":
                        w = -w
                    target = (
                        {c: int(w[c] / marks[c]) for c in w.index} if not final else {}
                    )
                    for coin in coins:
                        want = target.get(coin, 0) - pos[coin]
                        if not want:
                            continue
                        f = frames[coin]
                        gated = None
                        done = 0
                        px = None
                        quote = None
                        if at in f.index:
                            quote = float(f.loc[at, "ask" if want > 0 else "bid"])
                            if causal and not final:
                                gated, done, quote, px = gated_fill(
                                    root,
                                    univ[coin]["ticker"],
                                    at,
                                    want,
                                    quote,
                                    check == "gated-prints",
                                )
                                if funding[coin].ts.between(at + 1, at + 180).any():
                                    raise ValueError(
                                        "Funding event overlaps delayed order"
                                    )
                            elif check == "quote":
                                done, px = want, quote
                            else:
                                done, px = tape_fill(
                                    root, univ[coin]["ticker"], at, want, quote, window
                                )
                        if done:
                            notional = abs(done * px)
                            cost = 0.0012 * notional
                            extra += 0.0005 * notional
                            fee += cost
                            cash -= done * px + cost
                            pos[coin] += done
                        fills.append(
                            {
                                "clock": at,
                                "coin": coin,
                                "want": int(want),
                                **(
                                    {
                                        "submitted_lots": int(gated or 0)
                                        if not final
                                        else int(want),
                                        "arrival": at + 120 if not final else at,
                                    }
                                    if causal
                                    else {}
                                ),
                                "done": int(done),
                                "quote": quote,
                                "price": px,
                            }
                        )
                marks = {}
                for coin, q in pos[pos != 0].items():
                    mark_clock = (
                        at + 3600 if causal and day.weekday() == 0 and not final else at
                    )
                    f = frames[coin].loc[:mark_clock]
                    if f.empty:
                        raise ValueError(f"Unmarked holding {coin}")
                    last_quote = f.iloc[-1]
                    marks[coin] = (last_quote.ask + last_quote.bid) / 2
                position_value = sum(pos[c] * v for c, v in marks.items())
                gross = sum(abs(pos[c] * v) for c, v in marks.items())
                curve.append(
                    {
                        "clock": at,
                        "net": cash + position_value,
                        "stress": cash + position_value - extra,
                        "gross": gross,
                        "funding": payments,
                        "fees": fee,
                    }
                )
            reserve = 0.0
            unpriced = {}
            for coin, q in pos[pos != 0].items():
                f = frames[coin].loc[:prev]
                last_quote = f.iloc[-1]
                px = last_quote.bid if q > 0 else last_quote.ask
                # Include a conservative marked exit in the final equity, explicitly labeling inventory.
                reserve += abs(q) * (
                    abs(px - (last_quote.ask + last_quote.bid) / 2) + 0.0017 * px
                )
                unpriced[coin] = {
                    "lots": int(q),
                    "mark": float(px),
                    "age_seconds": int(prev - f.index[-1]),
                }
            result = pd.DataFrame(curve)
            log = pd.DataFrame(fills)
            tag = f"{strat}-{check}"
            log.to_csv(root / f"fills-{tag}.csv", index=False)
            result.to_csv(root / f"equity-{tag}.csv", index=False)
            equity = np.r_[0, result.stress.to_numpy()]
            equity[-1] -= reserve
            pnl = np.diff(equity)
            n = len(pnl)
            ci = {}
            for block in (3, 28):
                rng = np.random.default_rng(2943)
                picks = rng.integers(
                    n - block + 1, size=(5000, int(np.ceil(n / block)))
                )
                ids = (picks[:, :, None] + np.arange(block)).reshape(5000, -1)[:, :n]
                ci[str(block)] = np.quantile(pnl[ids].mean(1), [0.025, 0.975]).tolist()
            weekly = (
                pd.Series(pnl, index=pd.to_datetime(result.clock, unit="s", utc=True))
                .resample("W-SUN")
                .sum()
            )
            all_scores[tag] = {
                "net": float(result.net.iat[-1]),
                "stressed_marked": float(equity[-1]),
                "terminal_exit_reserve": reserve,
                "terminal_inventory": unpriced,
                "fees": fee,
                "funding": payments,
                "peak_gross": float(result.gross.max()),
                "drawdown": float(np.max(np.maximum.accumulate(equity) - equity)),
                "tickets": len(log),
                "filled_tickets": int((log.done != 0).sum()),
                "requested_lots": int(log.want.abs().sum()),
                "filled_lots": int(log.done.abs().sum()),
                "positive_weeks": int((weekly > 0).sum()),
                "weeks": len(weekly),
                "best_week": float(weekly.max()),
                "worst_week": float(weekly.min()),
                "stressed_mean_daily_ci": ci,
            }
            print(tag, all_scores[tag], flush=True)
    (
        root
        / (
            "gated.json"
            if causal
            else ("transfer.json" if window == 60 else "transfer-15s.json")
        )
    ).write_text(json.dumps(all_scores, indent=2) + "\n")


def launch_test(reference_root, carry):
    root = reference_root / "launch"
    root.mkdir(exist_ok=True)
    first, last = date(2026, 6, 1), date(2026, 7, 6)
    exchange_data(root, carry, first, last)
    local = root / "carry"
    local.mkdir(exist_ok=True)
    universe = json.loads((carry / "universe.json").read_text())
    (local / "universe.json").write_text(json.dumps(universe))
    for coin, spec in universe.items():
        path = local / "funding" / f"{coin}.parquet"
        if not spec["available"] or path.exists():
            continue
        rows = []
        for lo in range(stamp(first), stamp(last) + 86400, 14 * 86400):
            data = get_perps(
                "/funding_rates/historical",
                ticker=spec["ticker"],
                start_ts=lo,
                end_ts=min(lo + 14 * 86400, stamp(last) + 86400),
            )["funding_rates"]
            rows.extend(
                (
                    epoch(r["funding_time"]),
                    float(r["funding_rate"]),
                    float(r["mark_price"]),
                )
                for r in data
                if r["market_ticker"] == spec["ticker"]
            )
        f = (
            pd.DataFrame(rows, columns=["ts", "rate", "mark"])
            .drop_duplicates()
            .sort_values("ts")
        )
        if f.ts.duplicated().any():
            raise ValueError(coin)
        store_frame(f, path)
    transfer(root, local, first=first, last=last, reference_root=reference_root)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "action",
        choices=[
            "spot",
            "select",
            "exchange",
            "test",
            "sensitivity",
            "launch",
            "gated",
        ],
    )
    p.add_argument("root", type=Path)
    p.add_argument("--carry", type=Path, default=Path("output/hedged-funding"))
    a = p.parse_args()
    if a.action == "select":
        select(a.root)
    elif a.action == "gated":
        transfer(a.root, a.carry, causal=True)
        transfer(
            a.root / "launch",
            a.root / "launch" / "carry",
            first=date(2026, 6, 1),
            last=date(2026, 7, 6),
            reference_root=a.root,
            causal=True,
        )
    elif a.action == "launch":
        launch_test(a.root, a.carry)
    elif a.action == "sensitivity":
        transfer(a.root, a.carry, window=15)
    else:
        {"spot": spot, "exchange": exchange_data, "test": transfer}[a.action](
            a.root, a.carry
        )
