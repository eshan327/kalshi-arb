"""Assemble the research receipt and draw the frozen rule's holdout equity curve."""

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
from panel_features import PRIMARY
from panel_search import END, PARAMS, TEST


def digests(root):
    sources = {}
    for directory in (
        "terms",
        "mirror",
        "ticks",
        "official",
        "flow",
        "underlying",
        "perps",
        "funding",
        "verticals",
        "arrival_prints",
        "exchange_arrivals",
    ):
        paths = sorted((root / directory).rglob("*.parquet"))
        digest = hashlib.sha256()
        for path in paths:
            with path.open("rb") as handle:
                checksum = hashlib.file_digest(handle, "sha256").hexdigest()
            digest.update(f"{path.relative_to(root).as_posix()} {checksum}\n".encode())
        sources[directory] = {"files": len(paths), "manifest_sha256": digest.hexdigest()}
    return sources


def summarize(root, dest):
    def read(name):
        return json.loads((root / name).read_text())

    policy = read("selection.json")["policy"]
    folds = []
    forecasts = []
    for k in (1, 2, 3):
        trial = pd.read_parquet(root / f"validation-{k}.parquet")
        for key in PARAMS:
            trial = trial[trial[key] == policy[key]]
        folds.extend(trial.to_dict("records"))
        f = pd.read_csv(root / f"validation-forecasts-{k}.csv")
        f["fold"] = k
        forecasts.extend(f.to_dict("records"))
    ranked = pd.read_csv(root / "ranked-policies.csv")
    best = ranked.drop_duplicates("method")[
        ["method", "worst", "min_entries", "validation_net"]
    ].to_dict("records")
    f = pd.read_parquet(
        root / "features.parquet",
        columns=["ticker", "h", "coin", "mid", "basis_digital", "tape_last", "u3"],
    )
    counts = {col: int(f[col].notna().sum()) for col in ["mid", "basis_digital", "tape_last", "u3"]}
    trades = pd.read_csv(root / "holdout-ledger-1.csv")
    trades = trades[trades.coin.isin(PRIMARY)].copy()
    trades["date"] = pd.to_datetime(trades.ts, unit="s", utc=True).dt.date.astype(str)
    daily = trades.groupby("date")[["net", "fees", "stress"]].sum().round(5)
    print_prices = pd.read_csv(root / "holdout-print-ledger.csv").set_index("ticker").entry_price
    official = (
        pd.read_csv(root / "holdout-exchange-ledger.csv")
        .set_index("ticker")
        .entry_price.reindex(print_prices.index)
    )
    same = np.isclose(official, print_prices, equal_nan=True)
    data = {
        "archive": read("audit.json"),
        "local_partition_manifests": digests(root),
        "features": {
            "decisions": len(f),
            "tickers": f.ticker.nunique(),
            "assets": f.coin.nunique(),
            "nonmissing": counts,
        },
        "validation_folds": folds,
        "best_per_family": best,
        "validation_forecasts": forecasts,
        "selection": read("selection.json"),
        "holdout": read("holdout.json"),
        "primary_daily_dollars": daily.to_dict("index"),
        "print_archive": read("print-check.json"),
        "official_transactions": read("exchange-check.json"),
        "both_trade_sources": {
            "overlapping_signals": len(same),
            "identical_price_or_absence": int(same.sum()),
        },
        "fresh_depth": read("depth.json"),
        "verticals": read("verticals/summary.json"),
        "perps_relative_value": read("perps-pair.json"),
    }
    dest.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n")


def export_trades(root, path):
    bars = pd.read_csv(root / "holdout-ledger-1.csv")
    bars = bars[bars.coin.isin(PRIMARY)]
    prints = pd.read_csv(root / "holdout-exchange-ledger.csv")
    fields = [
        "ticker",
        "coin",
        "ts",
        "side",
        "decision_bid",
        "decision_ask",
        "edge",
        "entry_price",
        "sale",
        "fees",
        "net",
        "stress",
    ]
    compare = prints[["ticker", "filled", "entry_price", "net", "stress"]].rename(
        columns={
            "filled": "print_observed",
            "entry_price": "print_price",
            "net": "print_net",
            "stress": "print_stress",
        }
    )
    bars[fields].merge(compare, on="ticker", validate="one_to_one").sort_values(
        ["ts", "coin"]
    ).to_csv(path, index=False, float_format="%.6f")


def figure(root, path):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.dates as mdates
    import matplotlib.pyplot as plt

    df = pd.read_csv(root / "holdout-ledger-1.csv")
    df = df[df.coin.isin(PRIMARY)].copy()
    df["gross"] = df.net + df.fees
    idx = pd.to_datetime(df.ts, unit="s", utc=True).dt.floor("D")
    start = pd.Timestamp(TEST, unit="s", tz="UTC")
    end = pd.Timestamp(END, unit="s", tz="UTC")
    dates = pd.date_range(start, end, inclusive="left")
    sums = df.groupby(idx)[["gross", "net", "stress"]].sum().reindex(dates, fill_value=0)
    values = np.vstack([np.zeros(3), sums.cumsum().values])
    fig, ax = plt.subplots(figsize=(8.2, 4.1), layout="constrained")
    colors = ["#79909e", "#166b8c", "#b94d30"]
    for i, label in enumerate(["Before fees", "After fees", "After fees and 1¢ / entry"]):
        ax.plot(pd.date_range(start, end), values[:, i], label=label, color=colors[i], lw=2)
    ax.axhline(0, color="0.45", linewidth=0.7)
    ax.grid(axis="y", alpha=0.17)
    ax.set_title("Cumulative paper P&L on the five-asset holdout", loc="left", weight="bold")
    ax.set_ylabel("Dollars · one contract per entry")
    ax.set_xlabel("November 2026 · UTC day boundary")
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%b %d"))
    ax.spines[["top", "right"]].set_visible(False)
    ax.legend(frameon=False, loc="lower left", fontsize=9)
    fig.savefig(path, dpi=170)
    plt.close(fig)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    p.add_argument("--metrics", type=Path)
    p.add_argument("--ledger", type=Path)
    p.add_argument("--figure", type=Path)
    a = p.parse_args()
    if a.metrics:
        summarize(a.root, a.metrics)
    if a.ledger:
        export_trades(a.root, a.ledger)
    if a.figure:
        figure(a.root, a.figure)
