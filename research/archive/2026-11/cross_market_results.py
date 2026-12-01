"""Publish reproducible research ledgers or inspect the current paper observations."""

import argparse
import json
import math
import time
import zipfile
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pandas as pd
from cross_market_paper import schedule
from fixing_campaign import COUNT, FIRST

from research_signals import scheduled_fee


def utc(ts):
    return datetime.fromtimestamp(ts, UTC).isoformat()


def paper(root, now):
    windows = {"gold": [], "BTC-hourly": [], "ETH-hourly": [], "race": []}
    for t, close, kind in schedule():
        for key in ["gold"] if kind == "gold" else ["BTC-hourly", "ETH-hourly"]:
            windows[key].append((t, root / "paper" / f"{t}-{kind}.jsonl"))
    for i in range(COUNT):
        close = FIRST + i * 900
        windows["race"].append((close - 30, root / "fixing-paper" / "decisions" / f"{close}.jsonl"))
    result = {}
    for key, events in windows.items():
        counts = Counter()
        net = 0.0
        for t, path in events:
            if t + 65 > now:
                continue
            counts["elapsed"] += 1
            if not path.is_file():
                counts["no_receipt"] += 1
                continue
            records = [json.loads(s) for s in path.read_text().splitlines() if s.strip()]
            coin = "GOLD" if key == "gold" else key.split("-")[0]
            d = next(
                (
                    r
                    for r in records
                    if r["event"] == "decision" and (key == "race" or r.get("coin") == coin)
                ),
                None,
            )
            if not d:
                counts["no_decision"] += 1
                continue
            if not (d.get("selected") if key == "race" else d.get("signal")):
                counts["abstentions"] += 1
                continue
            counts["signals"] += 1
            if key == "race":
                entry = next(
                    (r for r in records if r["event"] == "paper_arrival" and r.get("filled")), None
                )
                settlement = next(
                    (r for r in records if r["event"] == "complete" and r.get("net") is not None),
                    None,
                )
            else:
                entry = next(
                    (
                        r
                        for r in records
                        if r["event"] == "paper_entry"
                        and r["ticker"] == d["ticker"]
                        and r.get("price") is not None
                    ),
                    None,
                )
                settlement = next(
                    (
                        r
                        for r in records
                        if r["event"] == "settlement" and r["ticker"] == d["ticker"]
                    ),
                    None,
                )
            if not entry:
                counts["no_recorded_fill"] += 1
                continue
            counts["fills"] += 1
            if settlement:
                counts["settled"] += 1
                net += settlement["net"]
            else:
                counts["pending_settlement"] += 1
        next_clock = next((t for t, _ in events if t > now), None)
        result[key] = dict(
            planned=len(events),
            **{
                k: counts[k]
                for k in (
                    "elapsed",
                    "no_receipt",
                    "no_decision",
                    "abstentions",
                    "signals",
                    "no_recorded_fill",
                    "fills",
                    "pending_settlement",
                    "settled",
                )
            },
            fee_net=round(net, 5),
            stressed=round(net - 0.01 * counts["settled"], 5),
            next_decision=utc(next_clock) if next_clock else None,
        )
    return result


def metal_diagnostics(root):
    frames = [pd.read_csv(root / (k + "-orders.csv")) for k in ("earlier-metals", "metals")]
    orders = pd.concat(frames).query("model=='four' and check=='joint'").copy()
    orders["date"] = pd.to_datetime(orders.clock + 300, unit="s", utc=True).dt.normalize()
    payout = (orders.outcome == (orders.side == "yes")).astype(float)
    orders["decision_cap_return"] = payout - orders.cap - orders.cap.map(scheduled_fee) - 0.01
    ranges = [
        pd.date_range(a, b, tz="UTC")
        for a, b in (("2026-09-11", "2026-10-11"), ("2026-10-26", "2026-11-26"))
    ]
    result = {}
    for coin, g in orders.groupby("coin"):
        daily = g.groupby("date").stress.sum()
        simulations = np.zeros(5000)
        rng = np.random.default_rng(1902)
        series = []
        for dates in ranges:
            vals = daily.reindex(dates, fill_value=0).to_numpy()
            n = len(vals)
            starts = rng.integers(n - 2, size=(len(simulations), math.ceil(n / 3)))
            ix = (starts[:, :, None] + np.arange(3)).reshape(len(simulations), -1)[:, :n]
            simulations += vals[ix].sum(axis=1)
            series.extend(vals)
        path = np.r_[0, np.cumsum(series)]
        result[coin] = {
            "calendar_days": len(series),
            "signals": len(g),
            "fills": int(g.filled.sum()),
            "positive_days": int((np.array(series) > 0).sum()),
            "net": float(g.net.sum()),
            "fees": float(g.fee.sum()),
            "stress": float(g.stress.sum()),
            "gross": float(g.net.sum() + g.fee.sum()),
            "mean_at_decision_cap_filled": float(g.loc[g.filled, "decision_cap_return"].mean()),
            "mean_at_decision_cap_missed": float(g.loc[~g.filled, "decision_cap_return"].mean()),
            "extra_two_cents": float(g.net.sum() - 0.02 * g.filled.sum()),
            "best_day": float(max(series)),
            "ex_best_day": float(sum(series) - max(series)),
            "worst_day": float(min(series)),
            "max_close_to_close_drawdown": float((np.maximum.accumulate(path) - path).max()),
            "mean_daily_95pct": np.quantile(simulations / len(series), [0.025, 0.975]).tolist(),
        }
    return result


def plot_metals(root, dest):
    import matplotlib.dates as mdates
    import matplotlib.pyplot as plt

    fig, axes = plt.subplots(1, 2, figsize=(9.4, 4.2), sharey=True, layout="constrained")
    for ax, study, start, end in zip(
        axes,
        ("earlier-metals", "metals"),
        ("2026-09-11", "2026-10-26"),
        ("2026-10-11", "2026-11-26"),
        strict=True,
    ):
        orders = pd.read_csv(root / f"{study}-orders.csv")
        orders = orders.query("model == 'four' and check == 'joint'").copy()
        orders["date"] = pd.to_datetime(orders.clock + 300, unit="s", utc=True).dt.normalize()
        days = pd.date_range(start, end, tz="UTC")
        for asset, color in (("GOLD", "#9b650a"), ("SILVER", "#466784")):
            daily = (
                orders.loc[orders.coin == asset]
                .groupby("date")
                .stress.sum()
                .reindex(days, fill_value=0)
            )
            path = pd.concat(
                [pd.Series([0.0], index=[days[0] - pd.Timedelta(days=1)]), daily]
            ).cumsum()
            ax.plot(path.index, path.values, label=asset.title(), c=color, linewidth=2)
        ax.set_title(f"{days[0]:%b %d} – {days[-1]:%b %d}", loc="left")
        ax.axhline(0, c="#666", lw=0.7)
        ax.xaxis.set_major_locator(mdates.WeekdayLocator(interval=2))
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%b %d"))
        ax.grid(axis="y", alpha=0.2)
        ax.spines[["top", "right"]].set_visible(False)
    axes[0].set_ylabel("Cumulative simulated P&L (USD)")
    axes[1].legend(frameon=False)
    fig.suptitle("Four-anchor metals pricing after fees and 1¢ per filled contract", weight="bold")
    fig.savefig(dest / "cross_market_metals.png", dpi=160)
    plt.close(fig)


def publish(root, dest):
    names = [
        "weekly",
        "hourly",
        "extended-hourly",
        "reverse",
        "metals",
        "earlier-metals",
        "portability/transfer",
        "race-baskets",
        "quarterly-carry",
    ]
    metrics = {k: json.loads((root / (k + ".json")).read_text()) for k in names}
    metrics["metals_combined"] = metal_diagnostics(root)
    plot_metals(root, dest)
    manifests = [
        json.loads(p.read_text()) for p in sorted((root / "portability/input").glob("*/*/*.json"))
    ]
    metrics["monthly_archive_status"] = dict(Counter(m["status"] for m in manifests))
    (dest / "cross_market_metrics.json").write_text(
        json.dumps(metrics, indent=2, allow_nan=False) + "\n"
    )
    with zipfile.ZipFile(
        dest / "cross_market_ledgers.zip", "w", compression=zipfile.ZIP_DEFLATED
    ) as z:
        for k in names:
            p = root / (k + "-orders.csv")
            z.write(p, p.relative_to(root))
        for p in sorted(root.glob("*-forecasts.csv")):
            z.write(p, p.name)
        for p in sorted(root.glob("live-race-*.jsonl")):
            z.write(p, p.name)
        z.write(root / "fixing-paper/registration.json", "fixing-paper/registration.json")
        first_gold = next(t for t, _, kind in schedule() if kind == "gold")
        first_hourly = next(t for t, _, kind in schedule() if kind == "hourly")
        examples = [
            root / "paper" / f"{first_gold}-gold.jsonl",
            root / "paper" / f"{first_hourly}-hourly.jsonl",
            root / "fixing-paper" / "decisions" / f"{FIRST}.jsonl",
        ]
        for receipt in examples:
            if receipt.exists() and any(
                json.loads(line)["event"] == "decision" for line in receipt.read_text().splitlines()
            ):
                z.write(receipt, receipt.relative_to(root))
        additional = [
            json.loads(p.read_text()) for p in sorted((root / "quarterly/source").glob("*.json"))
        ]
        z.writestr("quarterly-binance-sources.csv", pd.DataFrame(additional).to_csv(index=False))
        z.writestr("binance-monthly-sources.csv", pd.DataFrame(manifests).to_csv(index=False))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action", choices=["paper", "publish"])
    cli.add_argument("--out", type=Path, default=Path("output/cross-market"))
    cli.add_argument("--dest", type=Path, default=Path(__file__).parent)
    args = cli.parse_args()
    if args.action == "publish":
        publish(args.out, args.dest)
    else:
        print(json.dumps(paper(args.out, time.time()), indent=2))
