"""Replay fixed portfolio hypotheses on archived Kalshi crypto Perps."""

import argparse
import hashlib
import io
import zipfile
import json
from pathlib import Path

import numpy as np
import pandas as pd
import reference_data
import semester_perps as sim
from signal_grid.data import PERPS, stamp
from signal_grid.perps import DAY

HERE = Path(__file__).resolve().parent
FIRST = stamp("2026-07-01")
LAST = stamp("2026-11-26")


def history():
    archive = HERE / "crypto_perps.zip"
    if (
        hashlib.sha256(archive.read_bytes()).hexdigest()
        != "d850bcf6e6b8570dc5ac145fb18cca1cc8530694347ed3e1b1e148b97cde9f15"
    ):
        raise ValueError(
            "Historical portfolio inputs differ from the published archive"
        )
    with zipfile.ZipFile(archive) as z:

        def frame(name):
            return pd.read_parquet(io.BytesIO(z.read(name + ".parquet")))

        underlying = frame("underlying")
        iv = pd.Series(reference_data.hydrate(), name="DVOL", dtype=float).reindex(
            underlying.index
        )
        return (
            underlying,
            iv,
            frame("venue"),
            dict(tuple(frame("funding").groupby("coin"))),
            dict(tuple(frame("liquidation").groupby("coin"))),
        )


def cap(w):
    scale = (
        pd.concat([w.abs().sum(axis=1), 4 * w.abs().max(axis=1)], axis=1)
        .max(axis=1)
        .clip(lower=1)
    )
    return w.div(scale, axis=0)


def residual_weights(close):
    ret = np.log(close).diff()
    beta = ret.rolling(60).cov(ret.BTC).div(ret.BTC.rolling(60).var(), axis=0)
    score = (
        (ret - beta.shift().mul(ret.BTC, axis=0)).rolling(28).sum().drop(columns="BTC")
    )
    ranks = score.rank(axis=1, method="first")
    w = 0.25 * (
        (ranks > len(ranks.columns) - 2).astype(float) - (ranks <= 2).astype(float)
    )
    w["BTC"] = -(w * beta[w.columns]).sum(axis=1)
    w = w.where(score.notna().all(axis=1) & beta.notna().all(axis=1), 0, axis=0)
    return cap(w[close.columns]).shift(2).fillna(0)


def block_interval(values):
    x = np.asarray(values, dtype=float)
    rng = np.random.default_rng(20261201)
    starts = rng.integers(len(x), size=(16000, (len(x) + 6) // 7, 1))
    idx = ((starts + np.arange(7)) % len(x)).reshape(len(starts), -1)[:, : len(x)]
    return np.quantile(x[idx].sum(axis=1), [0.025, 0.975]).tolist()


def run(inputs, strategies=None, weekdays=None, sizing_lag=2):
    close, iv, bars, funding, ticks = inputs
    if strategies is None:
        targets = sim.signal_weights(close, iv)
        targets.pop("btc")
        neutral = targets["primary"].copy()
        neutral["BTC"] -= neutral.sum(axis=1)
        targets["hedged"] = cap(neutral)
        targets["residual"] = residual_weights(close)
        targets["reversal"] = -targets["residual"]
        controls = {
            name + "_btc": name for name in ("trend", "hedged", "residual", "reversal")
        }
        controls["btc"] = "primary"
        weekdays = {"residual": 0, "reversal": 0}
    else:
        targets = strategies
        controls = {name + "_btc": name for name in targets}
        weekdays = weekdays or {}
    units = pd.Series(sim.contract_sizes())
    # An already-posted funding observation establishes instrument availability before sizing.
    available = {c: g.ts.min() for c, g in funding.items()}
    previous = {k: sim.empty_book() for k in [*targets, *controls]}
    days = list(range(FIRST, LAST + DAY, DAY))
    clocks = [d + 60 for d in days] + [LAST + DAY - 60]
    rows = []

    def record(at):
        for model, v in previous.items():
            if v["equity"] is None or v["pnl"] is None:
                raise ValueError(f"Unmarked position {at} {model}")
            rows.append(
                {
                    "day": str(
                        pd.to_datetime(min(at, LAST + DAY - 1), unit="s").date()
                    ),
                    "model": model,
                    "pnl": v["pnl"],
                    "fees": v["fees"],
                    "stress": v["stress_cost"],
                    "funding": v["funding"],
                    "gross": v["gross"],
                    "equity": v["equity"],
                    "fills": len(v["fills"]),
                    **v["by_asset"],
                }
            )

    groups = dict(tuple(bars.groupby("ts")))
    for i, at in enumerate(clocks):
        day = at // DAY * DAY
        ref = (close.loc[day - sizing_lag * DAY] * units).to_dict()
        closing = at == clocks[-1]
        orders = {}
        for k in previous:
            old = previous[k]
            budget = max(0.0, min(sim.STARTING_CASH, old["equity"]))
            wanted = dict(old["lots"])
            name = controls.get(k, k)
            if closing:
                wanted = dict.fromkeys(PERPS, 0)
            elif (
                name not in weekdays
                or weekdays[name] == pd.Timestamp(day, unit="s").weekday()
            ):
                if k in controls:
                    signed = sum(
                        q * ref[c]
                        for c, q in orders[name]["target"].items()
                        if available[c] < at
                    )
                    wanted = dict.fromkeys(PERPS, 0)
                    wanted["BTC"] = int(np.clip(signed, -budget, budget) / ref["BTC"])
                else:
                    weights = targets[k].loc[day]
                    wanted = {
                        c: int(budget * weights[c] / ref[c]) if available[c] < at else 0
                        for c in PERPS
                    }
            orders[k] = {"target": wanted, "capital": budget, "start_lots": old["lots"]}
        books, tape = {}, {}
        for row in groups[at].itertuples():
            if not (
                np.isfinite(row.quoted_ask) and 0 < row.quoted_bid <= row.quoted_ask
            ):
                continue
            books[row.coin] = {
                "requested": at,
                "received": at,
                "bids": [[row.quoted_bid, 10**8]],
                "asks": [[row.quoted_ask, 10**8]],
            }
            tape[row.coin] = [
                [at + 1, side, float(price), int(n)]
                for side, price, n in (
                    ("bid", row.ask, row.ask_lots),
                    ("ask", row.bid, row.bid_lots),
                )
                if n >= 1 and np.isfinite(price) and price > 0
            ]
        prev = clocks[i - 1] if i else at - DAY
        rates = {
            c: g.loc[
                g.ts.between(prev + 67, at + 66), ["ts", "rate", "mark"]
            ].values.tolist()
            for c, g in funding.items()
        }
        for c in PERPS:
            if any(x["lots"][c] for x in previous.values()):
                sim._validate_rates(c, prev + 66, at + 66, rates[c])
        for k, old in list(previous.items()):
            role = "btc" if k in controls else k
            alloc = sim._reserve(
                old, role, orders[k], books, sim._funding_cash(old, rates)
            )
            previous[k] = sim.settle(
                old,
                role,
                {"order": orders[k], "allocations": alloc},
                books,
                tape,
                rates,
                at,
            )
        record(at)
    late = sim._historical_unwind(previous, clocks[-1] + 60, ticks, funding)
    record(clocks[-1] + 60)
    df = pd.DataFrame(rows)
    assert not any(n for v in previous.values() for n in v["lots"].values())
    slices = {
        "full": [0, len(days)],
        "July-August": [0, 62],
        "September": [62, 92],
        "October": [92, 123],
        "November": [123, len(days)],
    }
    out = {}
    for k, group in df.groupby("model"):
        daily = group.groupby("day").pnl.sum()
        bench_name = (
            "btc"
            if k == "primary"
            else k + "_btc"
            if k + "_btc" in controls
            else "cash"
        )
        bench = (
            df[df.model.eq(bench_name)].groupby("day").pnl.sum()
            if bench_name in previous
            else daily * 0
        )
        basis = daily - bench
        out[k] = {
            "net": float(daily.sum()),
            "fees": float(group.fees.sum()),
            "additional_cost": float(group.stress.sum()),
            "funding": float(group.funding.sum()),
            "fills": int(group.fills.sum()),
            "flat": True,
            "mean_gross_usd": float(group.iloc[: len(days)].gross.mean()),
            "by_period": {
                name: float(daily.iloc[i:j].sum()) for name, (i, j) in slices.items()
            },
            "by_asset": group[list(PERPS)].sum().to_dict(),
            "worst_day": float(daily.min()),
            "best_day": float(daily.max()),
            "maximum_drawdown": float(
                (
                    np.maximum.accumulate(np.r_[1000, 1000 + daily.cumsum()])
                    - np.r_[1000, 1000 + daily.cumsum()]
                ).max()
            ),
            "ex_best_week": float(daily.sum() - daily.rolling(7).sum().max()),
            "comparison": bench_name,
            "excess": float(basis.sum()),
            "block_interval": block_interval(basis),
        }
        assert abs(out[k]["net"] - sum(out[k]["by_asset"].values())) < 1e-6
    return out, df, late


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", type=Path, default=Path("output/semester/research/portfolio")
    )
    output = parser.parse_args().output
    stats, daily, _ = run(history())
    output.mkdir(parents=True, exist_ok=True)
    daily.to_csv(output / "daily.csv", index=False)
    (output / "results.json").write_text(
        json.dumps(stats, indent=2, allow_nan=False) + "\n"
    )
    for model in ("trend", "primary", "hedged", "residual", "reversal"):
        row = stats[model]
        benchmark = stats[row["comparison"]]
        print(
            f"{model:<10} net {row['net']:>+8.2f} USD, matched BTC {benchmark['net']:>+8.2f}, excess {row['excess']:>+8.2f}"
        )
    print(output / "daily.csv")


if __name__ == "__main__":
    main()
