"""Print the learned Perps portfolio for the next UTC decision using published daily files."""

import argparse
import io
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zipfile import ZipFile

import numpy as np
import pandas as pd
from learned_signal import combine, feature_set, fit, predict
from perps_portability import BASE
from quarterly_carry import archive
from semester_perps import contract_sizes
from signal_grid.data import PERPS, stamp, summarize_minutes
from signal_grid.perps import weights

DAY = 86400
HERE = Path(__file__).resolve().parent


def daily_input(root, date, coin):
    label = str(pd.Timestamp(date, unit="s").date())
    sym = coin + "USDT"
    url = f"{BASE}/futures/um/daily/klines/{sym}/1m/{sym}-1m-{label}.zip"
    names = [
        "ts",
        "open",
        "high",
        "low",
        "close",
        "volume",
        "notional",
        "prints",
        "buy",
        "buy_notional",
    ]
    raw = archive(root, url, [0, 1, 2, 3, 4, 5, 7, 8, 9, 10], names).copy()
    raw["ts"] = raw.ts.astype("int64")
    if not np.array_equal(np.sort(raw.ts.to_numpy()), np.arange(date, date + DAY, 60)):
        raise ValueError("Incomplete minute series for " + sym + " " + label)
    result = summarize_minutes(raw).iloc[0]
    return date, coin, result


def next_targets(day, root):
    t = stamp(day.isoformat())
    latest = t - 2 * DAY
    if latest + DAY > datetime.now(UTC).timestamp():
        raise ValueError("The requested signal requires an unfinished UTC day")
    with ZipFile(HERE / "validation" / "models.zip") as z:
        base = pd.read_parquet(io.BytesIO(z.read("observations.parquet")))
    by = {
        k: base[k].reindex(columns=PERPS)
        for k in base.columns.get_level_values(0).unique()
    }
    features, _, risk = feature_set(by)
    estimators, columns = fit(by, features, risk)
    last_complete = int(base.index[base["minutes"].eq(1440).all(axis=1)][-1])
    extended = base.reindex(range(int(base.index.min()), t + 1, DAY)).copy()

    jobs = [(d, c) for d in range(last_complete + DAY, latest + 1, DAY) for c in PERPS]
    with ThreadPoolExecutor(4) as pool:
        for d, c, row in pool.map(lambda job: daily_input(root, *job), jobs):
            for field, value in row.items():
                if (field, c) in extended.columns:
                    extended.at[d, (field, c)] = value
    # Data beyond the sizing reference cannot participate, including in historical invocations.
    extended.loc[extended.index > latest] = np.nan
    prediction_data = {k: extended[k] for k in by}
    x, _, _ = feature_set(prediction_data)
    score = combine(predict(estimators, columns, x))
    w = weights(score, "directional", 1).loc[t]
    ref = extended["close"].loc[latest] * pd.Series(contract_sizes())
    if (
        not np.isfinite(ref).all()
        or not (ref > 0).all()
        or not score.loc[t].notna().all()
    ):
        raise ValueError("The published inputs do not support a complete target")
    q = (1000 * w / ref).astype(int)
    return {
        "policy": "daily four-model vote, price/flow inputs, seven-day smoothing",
        "decision_utc": day.isoformat() + " 00:01",
        "latest_source_day": str(pd.Timestamp(latest, unit="s").date()),
        "from_flat_equity_usd": 1000,
        "target_lots": {c: int(q[c]) for c in PERPS},
        "net_target_usd": float((q * ref).sum()),
        "gross_target_usd": float((q.abs() * ref).sum()),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--date",
        type=lambda s: datetime.strptime(s, "%Y-%m-%d").date(),
        default=(datetime.now(UTC) + timedelta(days=1)).date(),
    )
    args = parser.parse_args()
    if args.date < datetime(2024, 1, 1).date():
        parser.error("date must follow the training period")
    print(
        json.dumps(
            next_targets(args.date, Path("output/semester/learned-inputs")), indent=2
        )
    )


if __name__ == "__main__":
    main()
