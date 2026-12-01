"""Price close-to-expiry Coin Race outcomes with the actual partial CF averaging windows."""

import argparse
import json
import time
from datetime import UTC, date, datetime
from pathlib import Path

import numpy as np
import pandas as pd
from coin_race import COINS, DRAWS, RACE
from panel_data import days, epoch, stamp, store_frame
from panel_depth import sweep
from panel_search import fees
from range_replication import TradeTape

from backtesting.cf import normalize_cf_history, one_second_boundary_ticks
from core.config import API_BASE_URL, KALSHI_ENV
from core.markets import MARKET_PROFILES
from data.kalshi_rest import candle_close
from data.kalshi_rest import (
    _get_json,
    _public_pages,
    get_cfbenchmarks_history,
    get_historical_cutoff,
    get_market_candlesticks,
)

DATES = list(days(date(2026, 9, 1), date(2026, 9, 30)))


def fixings(root):
    for d in DATES:
        for hour in (0, 12):
            t = stamp(d) + 3600 * hour
            for c in COINS:
                path = root / "fixes" / c / f"{t}.parquet"
                if path.exists():
                    continue
                raw = get_cfbenchmarks_history(
                    MARKET_PROFILES[c].index_id,
                    timestamp=datetime.fromtimestamp(t, UTC)
                    .isoformat(timespec="milliseconds")
                    .replace("+00:00", "Z"),
                )
                f = pd.DataFrame(
                    one_second_boundary_ticks(normalize_cf_history(raw)), columns=["ts", "price"]
                )
                f = f[f.ts.between(t, t + 3599)]
                store_frame(f, path)
        print(d, flush=True)


def bars(root):
    cutoff = epoch(get_historical_cutoff()["market_settled_ts"])
    archived = _public_pages("/historical/markets", "markets", {"series_ticker": RACE})
    for d in DATES:
        dst = root / "race-v2" / (str(d) + ".parquet")
        if dst.exists():
            continue
        start = stamp(d)
        wanted = {start + h * 3600 + k * 60 for h in (0, 12) for k in (30, 45, 60)}
        rows = [m for m in archived if epoch(m["close_time"]) in wanted]
        if max(wanted) >= cutoff - 86400:
            rows += _public_pages(
                "/markets",
                "markets",
                {
                    "series_ticker": RACE,
                    "status": "settled",
                    "min_close_ts": start - 1,
                    "max_close_ts": start + 86400,
                },
            )
        quotes = []
        for ticker, m in {m["ticker"]: m for m in rows}.items():
            cl = epoch(m["close_time"])
            if cl not in wanted:
                continue
            coin = (m.get("custom_strike") or {}).get("Cryptocurrency")
            if (
                coin not in COINS
                or "cfbenchmarks" not in m["rules_secondary"].lower()
                or "highest return" not in m["rules_primary"].lower()
            ):
                raise ValueError(ticker)
            page = get_market_candlesticks(
                RACE,
                ticker,
                start_ts=cl - 120,
                end_ts=cl - 60,
                archived=epoch(m["settlement_ts"]) < cutoff,
            )
            bar = next((b for b in page if b["end_period_ts"] == cl - 60), {})
            b = candle_close(bar, "yes_bid")
            a = candle_close(bar, "yes_ask")
            quotes.append(
                (
                    cl,
                    coin,
                    ticker,
                    float(m["settlement_value_dollars"]),
                    float(b) if b else np.nan,
                    float(a) if a else np.nan,
                )
            )
        store_frame(
            pd.DataFrame(quotes, columns=["close", "coin", "ticker", "payout", "bid", "ask"]), dst
        )
        print(d, len(quotes), flush=True)


def payout(returns):
    rounded = np.round(returns * 100, 3)
    tied = rounded == np.max(rounded, axis=-1, keepdims=True)
    return tied * np.floor(100 / tied.sum(axis=-1, keepdims=True)) / 100


def project(grid, cl, opening):
    cut = cl - 32
    history = grid.reindex(np.arange(cut - 300, cut + 1)).to_numpy()
    part = grid.reindex(np.arange(cl - 60, cut + 1)).to_numpy()
    if not np.isfinite(part).all() or not np.isfinite(opening).all() or (opening <= 0).any():
        return None
    returns = np.diff(np.log(history), axis=0)
    returns = returns[np.isfinite(returns).all(axis=1)]
    if len(returns) < 240:
        return None
    cov = np.cov(returns, rowvar=False)
    cov = 0.9 * cov + 0.1 * np.diag(np.diag(cov))
    if np.any(np.diag(cov) <= 0):
        return None
    remaining = 60 - len(part)
    terminal = (part.sum(0) + part[-1] * remaining) / 60 / opening - 1
    sd = np.sqrt(np.sum(np.arange(1, remaining + 1) ** 2)) / 60
    shock = DRAWS @ np.linalg.cholesky(cov).T * (2 * sd) * (part[-1] / opening)
    return payout(terminal + shock).mean(axis=0)


def order(p, bid, ask, tickers):
    offers = []
    for j, ticker in enumerate(tickers):
        for side, prob, price in (("yes", p[j], ask[j]), ("no", 1 - p[j], 1 - bid[j])):
            if not 0 < price < 1 or prob < 0.99:
                continue
            if np.isfinite(bid[j]) and np.isfinite(ask[j]) and bid[j] >= ask[j]:
                continue
            edge = prob - price - float(fees(price))
            if edge >= 0.02 - 1e-9:
                offers.append((edge, ticker, side, price, j))
    return sorted(offers, key=lambda v: (-v[0], v[1], v[2]))[:1]


def score(root):
    tape = TradeTape(root)
    ledger = []
    qa = []
    for day in DATES:
        q = pd.read_parquet(root / "race-v2" / f"{day}.parquet")
        for hr in (0, 12):
            start = stamp(day) + hr * 3600
            cols = [
                pd.read_parquet(root / "fixes" / c / f"{start}.parquet")
                .set_index("ts")
                .price.rename(c)
                for c in COINS
            ]
            grid = pd.concat(cols, axis=1)
            for cl in [start + 60 * k for k in (30, 45, 60)]:
                sub = q[q.close == cl].set_index("coin").reindex(COINS)
                if sub.ticker.isna().any():
                    continue
                opening = grid.reindex(np.arange(cl - 960, cl - 900)).to_numpy().mean(0)
                p = project(grid, cl, opening)
                if p is None:
                    continue
                final = grid.reindex(np.arange(cl - 60, cl)).to_numpy().mean(0)
                accurate = (
                    None
                    if not np.isfinite(final).all()
                    else bool(np.allclose(payout(final / opening - 1), sub.payout))
                )
                qa.append(
                    {"close": cl, "settlement_agrees": accurate, "max_probability": float(p.max())}
                )
                chosen = order(p, sub.bid.to_numpy(), sub.ask.to_numpy(), sub.ticker.to_list())
                if not chosen:
                    continue
                e, ticker, side, cap, j = chosen[0]
                y = sub.payout.iat[j] if side == "yes" else 1 - sub.payout.iat[j]
                trades = tape.read(ticker, cl - 29, cl - 24)
                prices = [x[3] if side == "yes" else 1 - x[3] for x in trades]
                direct = next(
                    (
                        v
                        for v, x in zip(prices, trades, strict=True)
                        if x[2] == side and 0 < v <= cap + 1e-8
                    ),
                    None,
                )
                through = any(
                    v < cap - 1e-8 and x[2] != side for v, x in zip(prices, trades, strict=True)
                )
                for check, px in (
                    ("indicated", cap),
                    ("transaction", direct),
                    ("through", cap if through else None),
                ):
                    cost = float(fees(px)) if px is not None else 0.0
                    net = y - px - cost if px is not None else 0.0
                    ledger.append(
                        {
                            "close": cl,
                            "ticker": ticker,
                            "side": side,
                            "cap": cap,
                            "edge": e,
                            "payout": y,
                            "check": check,
                            "price": px,
                            "fee": cost,
                            "net": net,
                            "stress": net - 0.01 * (px is not None),
                        }
                    )
        print(day, flush=True)
    df = pd.DataFrame(ledger)
    df.to_csv(root / "ledger.csv", index=False)
    quality = pd.DataFrame(qa)
    quality.to_csv(root / "qa.csv", index=False)
    result = {}
    for name, dates in (("diagnostic", DATES[:10]), ("confirmation", DATES[10:])):
        first = stamp(dates[0])
        end = stamp(dates[-1]) + 86400
        g = quality[quality.close.between(first, end - 1)]
        result[name] = {
            "modeled": len(g),
            "checkable": int(g.settlement_agrees.notna().sum()),
            "settlement_mismatches": int((g.settlement_agrees == False).sum()),
        }
        for check in ("indicated", "transaction", "through"):
            x = df[(df.check == check) & df.close.between(first, end - 1)]
            daily = (
                x.groupby(x.close // 86400)
                .stress.sum()
                .reindex(np.arange(first // 86400, end // 86400), fill_value=0)
            )
            n = len(daily)
            rng = np.random.default_rng(2944)
            sampled = (
                rng.integers(n - 2, size=(5000, int(np.ceil(n / 3))))[:, :, None] + np.arange(3)
            ).reshape(5000, -1)[:, :n]
            result[name][check] = {
                "signals": len(x),
                "fills": int(x.price.notna().sum()),
                "net": float(x.net.sum()),
                "fees": float(x.fee.sum()),
                "stress": float(x.stress.sum()),
                "positive_days": int((daily > 0).sum()),
                "stressed_daily_ci": np.quantile(
                    daily.to_numpy()[sampled].mean(1), [0.025, 0.975]
                ).tolist(),
            }
    (root / "summary.json").write_text(json.dumps(result, indent=2) + "\n")


def live(stream, out, cl):
    from data.kalshi_rest import (
        get_batch_candlesticks,
        get_open_markets,
        get_recent_index_values,
    )

    if KALSHI_ENV != "prod":
        raise ValueError("Expected production market data")

    def wait(t):
        while time.time() < t:
            time.sleep(min(4, max(0, t - time.time())))

    with out.open("x", buffering=1) as f:

        def save(event, **x):
            f.write(
                json.dumps(dict(received=time.time(), event=event, **x), allow_nan=False) + "\n"
            )

        save("registered", close=cl, decision=cl - 30)
        ids = {
            m["custom_strike"]["Cryptocurrency"]: m["ticker"]
            for m in get_open_markets(RACE)
            if epoch(m["close_time"]) == cl
        }
        opening = []
        for c in COINS:
            raw = get_recent_index_values(MARKET_PROFILES[c].index_id)
            fixes = {
                x["ts"]: x["price"]
                for x in one_second_boundary_ticks(normalize_cf_history(raw))
                if cl - 960 <= x["ts"] < cl - 900
            }
            if len(fixes) != 60:
                save("missing_opening", coin=c, fixes=len(fixes))
                return
            opening.append(np.mean(list(fixes.values())))
        save("opening", coins=COINS, averages=opening)
        if set(ids) != set(COINS):
            save("incomplete_race")
            return
        wait(cl - 59)
        banks = get_batch_candlesticks(list(ids.values()), cl - 120, cl - 60)
        bid = []
        ask = []
        for c in COINS:
            candle = next((b for b in banks[ids[c]] if b["end_period_ts"] == cl - 60), {})
            b = candle_close(candle, "yes_bid")
            a = candle_close(candle, "yes_ask")
            bid.append(float(b) if b is not None else np.nan)
            ask.append(float(a) if a is not None else np.nan)
        wait(cl - 30)
        records = []
        with stream.open() as capture:
            for line in capture:
                try:
                    r = json.loads(line)
                except json.JSONDecodeError:
                    break
                if "coin" in r and r["received"] <= cl - 30:
                    records.append(r)
        if not records:
            save("missing_stream")
            return
        g = (
            pd.DataFrame(records)
            .drop_duplicates(["ts", "coin"])
            .pivot(index="ts", columns="coin", values="value")
            .reindex(columns=COINS)
        )
        p = project(g, cl, np.array(opening))
        if p is None or time.time() > cl - 29:
            save("late_or_incomplete_model", ticks=len(g))
            return
        options = order(p, np.array(bid), np.array(ask), [ids[c] for c in COINS])
        save(
            "decision",
            probabilities=p.tolist(),
            tickers=[ids[c] for c in COINS],
            selected=options,
            bids=[None if not np.isfinite(v) else v for v in bid],
            asks=[None if not np.isfinite(v) else v for v in ask],
        )
        wait(cl - 29)
        selected = options[0][1] if options else None
        entry = None
        legs = []
        for ticker in sorted(ids.values(), key=lambda k: (k != selected, k)):
            start = time.time()
            book = _get_json(f"{API_BASE_URL}/markets/{ticker}/orderbook")["orderbook_fp"]
            received = time.time()
            row = {"ticker": ticker, "requested": start, "received": received}
            for side, other in (("yes", "no"), ("no", "yes")):
                levels = book[other + "_dollars"]
                cap = options[0][3] if ticker == selected and side == options[0][2] else 1.0
                px = sweep({100 * float(k): float(v) for k, v in levels}, limit=cap)
                row[side] = float(px) if np.isfinite(px) else None
            legs.append(row)
            if selected == ticker:
                _, _, side, cap, _ = options[0]
                if received <= cl - 24 and row[side] is not None and row[side] <= cap + 1e-8:
                    entry = row[side]
                save(
                    "paper_arrival",
                    ticker=ticker,
                    side=side,
                    cap=cap,
                    price=row[side],
                    filled=entry is not None,
                )
        save("books", levels=legs)
        wait(cl + 5)
        payouts = {}
        while time.time() < cl + 600 and len(payouts) < 5:
            for c in COINS:
                if c in payouts:
                    continue
                m = _get_json(f"{API_BASE_URL}/markets/{ids[c]}")["market"]
                if m.get("result") and m.get("settlement_value_dollars") is not None:
                    payouts[c] = float(m["settlement_value_dollars"])
            if len(payouts) < 5:
                time.sleep(4)
        net = 0.0
        if entry is not None:
            _, _, side, _, j = options[0]
            y = payouts.get(COINS[j])
            net = (
                None if y is None else (y if side == "yes" else 1 - y) - entry - float(fees(entry))
            )
        save("complete", payouts=payouts, paper_entries=int(entry is not None), net=net)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task", choices=["fixings", "bars", "score", "live"])
    parser.add_argument("root", type=Path)
    parser.add_argument("--stream", type=Path)
    parser.add_argument("--close", type=int)
    a = parser.parse_args()
    if a.task == "live":
        live(a.stream, a.root, a.close)
    else:
        {"fixings": fixings, "bars": bars, "score": score}[a.task](a.root)
