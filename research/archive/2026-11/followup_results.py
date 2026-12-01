"""Package the independent trading studies and render the portfolio transfer figure."""

import argparse
import json
import zipfile
from pathlib import Path

import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import pandas as pd


def publish(root, dest):
    def load(path):
        return json.loads((root / path).read_text())

    momentum = root / "perps-momentum"
    files = {
        "coin_race": "coin-race/test.json",
        "closing_fix": "fixing-race/summary.json",
        "hourly_replication": "replication/summary.json",
        "hourly_interpolation": "replication/hourly-implied.json",
        "hedged_funding": "hedged-funding/summary.json",
        "momentum": "perps-momentum/transfer.json",
        "momentum_gated": "perps-momentum/gated.json",
        "momentum_gated_launch": "perps-momentum/launch/gated.json",
        "momentum_launch": "perps-momentum/launch/transfer.json",
        "momentum_short_window": "perps-momentum/transfer-15s.json",
        "momentum_exit": "perps-momentum/liquidation.json",
        "momentum_launch_exit": "perps-momentum/launch/liquidation.json",
        "passive_quote": "passive-btc/summary.json",
        "passive_trade": "passive-btc/trade-summary.json",
    }
    scores = {k: load(p) for k, p in files.items()}
    b = load("replication/fresh-books.json")
    scores["fresh_pairs"] = {
        "baskets": len(b["baskets"]),
        "fully_displayed": sum(
            all(r["one_contract"] is not None for r in g) for g in b["baskets"]
        ),
        "perps_with_spot": len(b["perps_spot"]),
        "matched_lots": sum(r["matched_one_lot"] for r in b["perps_spot"]),
    }
    depth = [
        json.loads(s)
        for s in (momentum / "depth-forward.jsonl").read_text().splitlines()
    ]
    scores["momentum_depth"] = {
        k: {r["coin"]: r["fill"]["lots"] for r in depth if r["event"] == k}
        for k in ("book", "trade_window")
    }
    scores["momentum_depth"]["target"] = next(
        r["lots"] for r in depth if r["event"] == "targets"
    )
    gated = [
        json.loads(line)
        for line in (momentum / "gated-forward.jsonl").read_text().splitlines()
    ]
    scores["prospective_gated_lots"] = {
        r["coin"]: r["fill"]["lots"] for r in gated if r["event"] == "gated_book"
    }
    (dest / "followup_metrics.json").write_text(json.dumps(scores, indent=2) + "\n")
    patterns = [
        "coin-race/ledger-*.csv",
        "coin-race/forward*.jsonl",
        "fixing-race/*.csv",
        "replication/*ledger.csv",
        "replication/fresh-books.json",
        "hedged-funding/*.csv",
        "perps-momentum/*.csv",
        "perps-momentum/launch/*.csv",
        "perps-momentum/depth-forward.jsonl",
        "perps-momentum/gated-forward.jsonl",
        "perps-momentum/monday-2026-11-30-gated.jsonl",
        "perps-momentum/monday-2026-12-07-exit.jsonl",
        "passive-btc/trade-orders.csv",
        "passive-btc/orders.csv",
    ]
    with zipfile.ZipFile(
        dest / "followup_ledgers.zip", "w", compression=zipfile.ZIP_DEFLATED
    ) as archive:
        for pattern in patterns:
            for path in sorted(root.glob(pattern)):
                archive.write(path, path.relative_to(root))
    fig, ax = plt.subplots(figsize=(8.4, 4.4), layout="constrained")
    colors = {
        "selected-prints": "#12655c",
        "selected-quote": "#a43e3c",
        "long-prints": "#637285",
    }
    labels = {
        "selected-prints": "Momentum · volume-limited",
        "selected-quote": "Momentum · full quoted size",
        "long-prints": "Long-only · volume-limited",
    }
    for key, color in colors.items():
        f = pd.read_csv(momentum / f"equity-{key}.csv")
        if key in scores["momentum_exit"]:
            f.loc[f.index[-1], "stress"] = scores["momentum_exit"][key]["stressed"]
        ax.plot(
            pd.to_datetime(f.clock, unit="s", utc=True),
            f.stress,
            label=labels[key],
            c=color,
            lw=2 if key.startswith("selected") else 1.25,
        )
    ax.axhline(0, lw=0.8, c="#777777")
    ax.set_title(
        "The same momentum signals produced different portfolios",
        loc="left",
        weight="bold",
    )
    ax.set_ylabel("Cumulative simulated P&L after stressed costs ($)")
    ax.xaxis.set_major_locator(mdates.MonthLocator())
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%b"))
    ax.grid(axis="y", alpha=0.2)
    ax.spines[["top", "right"]].set_visible(False)
    ax.legend(loc="upper left", fontsize=8, frameon=False)
    fig.savefig(dest / "momentum_transfer.png", dpi=165)
    plt.close(fig)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path, default=Path("output"))
    p.add_argument("--dest", type=Path, default=Path(__file__).parent)
    a = p.parse_args()
    publish(a.root, a.dest)
