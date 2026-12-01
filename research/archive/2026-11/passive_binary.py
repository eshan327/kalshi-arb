"""Replay both sides of a fixed BTC 15-minute passive quote through official trades."""

import argparse
import json
import math
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd
from panel_data import store_frame
from range_replication import TradeTape, makercost

from data.kalshi_rest import candle_close
from data.kalshi_rest import get_market_candlesticks

PERIODS = {
    "diagnostic": ("2026-11-02", "2026-11-08"),
    "confirmation": ("2026-11-09", "2026-11-26"),
    "january": ("2026-01-01", "2026-01-31"),
}


def limits(b, a):
    mid = (a + b) / 2
    if not (
        0 < b < a < 1
        and 0.02 - 1e-7 <= a - b <= 0.10 + 1e-7
        and 0.20 - 1e-7 <= mid <= 0.80 + 1e-7
    ):
        return None
    return price_pair(mid)


def price_pair(mid):
    yes = math.floor(100 * (mid - 0.05) + 1e-5) / 100
    no = 1 - math.ceil(100 * (mid + 0.05) - 1e-5) / 100
    return yes, no


def apply(tape, y, caps, touch):
    fills = []
    for side, cap in zip(("yes", "no"), caps, strict=True):
        for _, _, aggressor, px, size in tape:
            paid = px if side == "yes" else 1 - px
            if size < 1 or aggressor == side:
                continue
            crossed = paid <= cap + 1e-8 if touch else paid < cap - 1e-8
            if crossed:
                fills.append((side, cap, y if side == "yes" else 1 - y))
                break
    fee = sum(float(makercost(p)) for _, p, _ in fills)
    rounded = sum(
        math.ceil(float(makercost(p)) * 100 - 1e-8) / 100 for _, p, _ in fills
    )
    gross = sum(y - p for _, p, y in fills)
    return {
        "fills": len(fills),
        "sides": ",".join(s for s, _, _ in fills),
        "gross": gross,
        "fee": fee,
        "net": gross - fee,
        "stress": gross - fee - 0.01 * len(fills),
        "whole_cent_stress": gross - rounded - 0.01 * len(fills),
    }


def replay(root, panel, trade_reference=False):
    root.mkdir(parents=True, exist_ok=True)
    terms = pd.read_parquet(panel / "terms" / "BTC.parquet").query(
        "close_ts-open_ts == 900"
    )
    terms["date"] = pd.to_datetime(terms.close_ts, unit="s", utc=True).dt.strftime(
        "%Y-%m-%d"
    )
    jan = terms[
        terms.date.str.startswith("2026-01") & (terms.close_ts % (4 * 3600) == 0)
    ]
    path = root / "january-v2.parquet"
    if not path.exists():

        def one(m):
            t = int(m.close_ts) - 600
            raw = get_market_candlesticks(
                "KXBTC15M", m.ticker, start_ts=t - 60, end_ts=t, archived=True
            )
            bar = next((b for b in raw if b["end_period_ts"] == t), {})
            return (
                m.ticker,
                t,
                candle_close(bar, "yes_bid"),
                candle_close(bar, "yes_ask"),
            )

        with ThreadPoolExecutor(4) as pool:
            data = list(pool.map(one, jan.itertuples()))
        store_frame(pd.DataFrame(data, columns=["ticker", "ts", "bid", "ask"]), path)
    earlier = pd.read_parquet(path).astype({"bid": float, "ask": float})
    files = sorted((panel / "official").glob("2026-11-*.parquet"))
    recent = pd.read_parquet(
        files,
        columns=["ticker", "close_ts", "end_period_ts", "yes_bid", "yes_ask"],
        filters=[("coin", "=", "BTC")],
    )
    recent = (
        recent[recent.end_period_ts == recent.close_ts - 600]
        .drop(columns="close_ts")
        .rename(columns={"end_period_ts": "ts", "yes_bid": "bid", "yes_ask": "ask"})
    )
    comb = pd.concat([earlier, recent], ignore_index=True).drop_duplicates(
        ["ticker", "ts"], keep="first"
    )
    comb = comb.merge(
        terms[["ticker", "date", "result", "close_ts"]],
        on="ticker",
        validate="many_to_one",
    )
    comb = comb[comb.ts == comb.close_ts - 600]
    tape = TradeTape(root)
    rows = []
    report = {}
    for name, (first, last) in PERIODS.items():
        f = comb[comb.date.between(first, last)].copy()
        planned = terms[terms.date.between(first, last)]
        if name == "january" or trade_reference:
            f = f[f.close_ts % (4 * 3600) == 0]
            planned = planned[planned.close_ts % (4 * 3600) == 0]
        f["bid"] = pd.to_numeric(f.bid)
        f["ask"] = pd.to_numeric(f.ask)

        def score(m, name=name):
            t = int(m.ts)
            if trade_reference:
                sample = tape.read(m.ticker, t - 30, t + 61)
                prior = [r for r in sample if r[0] < t]
                if not prior or prior[-1][0] < t - 5:
                    return []
                vwap = sum(r[3] * r[4] for r in prior) / sum(r[4] for r in prior)
                if not 0.20 - 1e-8 <= vwap <= 0.80 + 1e-8:
                    return []
                caps = price_pair(vwap)
                if name != "january" and not (
                    0 < m.bid < m.ask < 1
                    and caps[0] < m.ask - 1e-8
                    and caps[1] < 1 - m.bid - 1e-8
                ):
                    return []
                raw = [r for r in sample if r[0] >= t + 1]
            else:
                caps = limits(m.bid, m.ask)
                if caps is None:
                    return []
                raw = tape.read(m.ticker, t + 1, t + 61)
            return [
                {
                    "period": name,
                    "date": m.date,
                    "ticker": m.ticker,
                    "bid": m.bid,
                    "ask": m.ask,
                    "yes_limit": caps[0],
                    "no_limit": caps[1],
                    "y": int(m.result == "yes"),
                    "mode": mode,
                    **apply(raw, int(m.result == "yes"), caps, mode == "touch"),
                }
                for mode in ("through", "touch")
            ]

        with ThreadPoolExecutor(4) as pool:
            for pair in pool.map(score, f.itertuples()):
                rows.extend(pair)
        summary = {
            "scheduled": len(planned),
            "valid_decision_books": int(
                ((f.bid > 0) & (f.ask < 1) & (f.bid < f.ask)).sum()
            ),
            "quotes_posted": sum(
                r["period"] == name and r["mode"] == "through" for r in rows
            ),
        }
        for mode in ("through", "touch"):
            g = pd.DataFrame(
                [r for r in rows if r["period"] == name and r["mode"] == mode]
            )
            calendar = pd.date_range(first, last).strftime("%Y-%m-%d")
            if g.empty:
                summary[mode] = {"fills": 0, "net": 0, "stress": 0}
                continue
            daily = (
                g.groupby("date")
                .stress.sum()
                .reindex(calendar, fill_value=0)
                .to_numpy()
            )
            n = len(daily)
            rng = np.random.default_rng(1968)
            ids = (
                rng.integers(n - 2, size=(5000, math.ceil(n / 3)))[:, :, None]
                + np.arange(3)
            ).reshape(5000, -1)[:, :n]
            summary[mode] = {
                "fills": int(g.fills.sum()),
                "paired": int((g.fills == 2).sum()),
                "single": int((g.fills == 1).sum()),
                "paired_stress": g.loc[g.fills == 2, "stress"].sum(),
                "single_stress": g.loc[g.fills == 1, "stress"].sum(),
                "net": g.net.sum(),
                "stress": g.stress.sum(),
                "whole_cent_stress": g.whole_cent_stress.sum(),
                "daily_mean_ci": np.quantile(
                    daily[ids].mean(axis=1), [0.025, 0.975]
                ).tolist(),
            }
        report[name] = summary
        print(name, summary, flush=True)
    pd.DataFrame(rows).to_csv(
        root / ("trade-orders.csv" if trade_reference else "orders.csv"), index=False
    )
    (root / ("trade-summary.json" if trade_reference else "summary.json")).write_text(
        json.dumps(report, indent=2) + "\n"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--panel", type=Path, default=Path("output/panel"))
    parser.add_argument("--trade-reference", action="store_true")
    a = parser.parse_args()
    replay(a.root, a.panel, a.trade_reference)
