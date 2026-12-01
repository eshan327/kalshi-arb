"""Test equal-dollar Kalshi Perps long/short pairs against an external basis benchmark."""

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd
from panel_search import END, FOLDS, TEST


def panels(root):
    snaps = []
    for pp in sorted((root / "perps").glob("*.parquet")):
        coin = pp.stem
        ep = root / "underlying" / coin
        if not ep.is_dir():
            continue
        p = pd.read_parquet(pp).set_index("end_period_ts").sort_index()
        ext = pd.read_parquet(ep).set_index("end_period_ts").close.sort_index()
        clocks = np.arange(FOLDS[0][0] - 7200, END, 60)
        p = p.reindex(clocks)
        ext = ext.reindex(clocks)
        valid = (p.bid > 0) & (p.ask >= p.bid)
        mid = ((p.bid + p.ask) / 2).where(valid)
        basis = np.log(mid / ext)
        center = basis.shift().rolling(120, min_periods=100).median()
        ask = p.ask.where(valid)
        bid = p.bid.where(valid)
        half = (np.log(ask) - np.log(bid)) / 2
        f = pd.DataFrame(
            {
                "short": 10000 * (np.log(bid / ext) - center - half),
                "long": 10000 * (np.log(ask / ext) - center + half),
                "open_ref": ext.shift(-1),
                "close_ref": ext.shift(-31),
            }
        )
        fund = pd.read_parquet(root / "funding" / pp.name)
        sorted_times = np.sort(fund.ts.to_numpy())
        f["funds"] = np.searchsorted(
            sorted_times, clocks + 31 * 60, side="right"
        ) - np.searchsorted(sorted_times, clocks + 60, side="right")
        for col in ("bid", "ask"):
            f["open_" + col] = p[col].where(valid).shift(-1)
            f["close_" + col] = p[col].where(valid).shift(-31)
        f = f.loc[(f.index % 3600 == 300) & (f.index >= FOLDS[0][0])].copy()
        f["coin"] = coin
        snaps.append(f)
    return pd.concat(snaps).sort_index()


def pairs(frame):
    ledger = []
    screens = []
    for clock, group in frame.groupby(level=0):
        avail = group.dropna(subset=["short", "long"])
        if len(avail) < 2:
            continue
        # Choose the best feasible pair using only decision-time prices.
        avail = avail.sort_values("coin")
        gaps = avail.short.to_numpy()[:, None] - avail.long.to_numpy()[None, :]
        np.fill_diagonal(gaps, -np.inf)
        i, j = np.unravel_index(np.argmax(gaps), gaps.shape)
        short, long = avail.iloc[i], avail.iloc[j]
        gap = float(gaps[i, j])
        screens.append({"clock": clock, "gap": gap})
        if gap < 30:
            continue
        for row, direction in ((short, -1), (long, 1)):
            entry = row.open_bid if direction == -1 else row.open_ask
            exit_ = row.close_ask if direction == -1 else row.close_bid
            entered = np.isfinite(entry)
            gross = direction * (exit_ / entry - 1) * 10000 if entered else 0.0
            fee = 5 * (1 + exit_ / entry) if entered else 0.0
            bench = direction * (row.close_ref / row.open_ref - 1) * 10000 if entered else 0.0
            ledger.append(
                {
                    "clock": clock,
                    "coin": row.coin,
                    "direction": direction,
                    "gap": short.short - long.long,
                    "entered": entered,
                    "missing_exit": entered and not np.isfinite(exit_),
                    "funds": int(row.funds) if entered else 0,
                    "gross": gross,
                    "fee": fee,
                    "net": gross - fee,
                    "external": bench,
                    "stress": gross - fee - 4 * int(entered),
                }
            )
    return pd.DataFrame(
        ledger,
        columns=[
            "clock",
            "coin",
            "direction",
            "gap",
            "entered",
            "missing_exit",
            "funds",
            "gross",
            "fee",
            "net",
            "external",
            "stress",
        ],
    ), pd.DataFrame(screens)


def stats(df, screens, lo, hi):
    df = df[df.clock.between(lo, hi - 1)]
    screens = screens[screens.clock.between(lo, hi - 1)]
    unresolved = int(df.missing_exit.sum())
    funds = int(df.funds.sum())
    if unresolved or funds:
        raise ValueError(
            f"Unresolved exits {unresolved} or funding exposures {funds}; require explicit valuation"
        )
    if df.loc[df.entered.astype(bool), "external"].isna().any():
        raise ValueError("Reference attribution missing")
    # Each leg has $100 initial notional; one bp is $0.01 per leg.
    dates = np.arange(lo // 86400, hi // 86400)
    daily = 0.01 * df.groupby(df.clock // 86400).stress.sum().reindex(dates, fill_value=0).astype(
        float
    )
    rng = np.random.default_rng(260726)
    blocks = rng.integers(0, len(daily) - 2, size=(6000, int(np.ceil(len(daily) / 3))))
    ix = (blocks[:, :, None] + np.arange(3)).reshape(6000, -1)[:, : len(daily)]
    return {
        "eligible_hours": len(screens),
        "max_gap_bps": float(screens.gap.max()),
        "days": len(dates),
        "signals": int(df.clock.nunique()),
        "filled_legs": int(df.entered.sum()),
        "orphans": int((df.groupby("clock").entered.sum() == 1).sum()),
        "missing_exits": unresolved,
        "funding_events": funds,
        "gross_dollars": float(df.gross.sum() * 0.01),
        "fees_dollars": float(df.fee.sum() * 0.01),
        "net_dollars": float(df.net.sum() * 0.01),
        "stress_dollars": float(df.stress.sum() * 0.01),
        "external_directional_dollars": float(df.external.sum() * 0.01),
        "net_after_directional_attribution": float((df.net - df.external).sum() * 0.01),
        "active_days": int(df.loc[df.entered.astype(bool), "clock"].floordiv(86400).nunique()),
        "positive_stressed_days": int((daily > 0).sum()),
        "stressed_daily_ci": np.quantile(
            daily.to_numpy()[ix].mean(axis=1), [0.025, 0.975]
        ).tolist(),
    }


def run(root):
    panel = panels(root)
    ledger, screens = pairs(panel)
    ledger.to_csv(root / "perps-pair-ledger.csv", index=False)
    data = {
        "coins": sorted(panel.coin.unique()),
        "calibration": stats(ledger, screens, FOLDS[0][0], TEST),
        "confirmation": stats(ledger, screens, TEST, END),
    }
    (root / "perps-pair.json").write_text(json.dumps(data, indent=2) + "\n")
    print(json.dumps(data))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    run(p.parse_args().root)
