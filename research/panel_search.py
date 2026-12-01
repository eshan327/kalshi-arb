"""Chronological model and execution-policy selection with a separately opened holdout."""

import argparse
import hashlib
import itertools
import json
from datetime import date
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from panel_data import stamp, store_frame
from panel_features import (
    FLOW_FEATURES,
    HORIZONS,
    PRIMARY,
    QUOTE_FEATURES,
    REF_FEATURES,
    TAPE_FEATURES,
)
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.impute import SimpleImputer
from sklearn.linear_model import Ridge
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from threadpoolctl import threadpool_limits

from core.markets import MARKET_PROFILES

TEST = stamp(date(2026, 11, 1))
END = stamp(date(2026, 11, 27))
FOLDS = [
    (stamp(date(2026, 9, 1)), stamp(date(2026, 9, 16))),
    (stamp(date(2026, 9, 16)), stamp(date(2026, 10, 1))),
    (stamp(date(2026, 10, 1)), TEST),
]
METHODS = (
    "market",
    "bucket",
    "reversion",
    "digital",
    "ridge-quote",
    "ridge-full",
    "ridge-full-strong",
    "tree-quote",
    "tree-full-2",
    "tree-full-4",
    "tree-tape",
    "direct-ridge",
    "direct-tree",
)
ENTRIES = ("limit", "cross")
EXITS = ("settle", "short")
PARAMS = ["method", "h", "entry", "exit", "edge", "spread", "volume", "direction"]


def fees(px):
    p = np.round(np.asarray(px, dtype=float), 5)
    return np.ceil(700 * p * (1 - p) - 1e-10) / 10000


def quoted(f):
    return (f.decision_bid > 0) & (f.decision_ask < 1) & (f.decision_ask > f.decision_bid)


def execution(f, entry, exit_, delay=1):
    """Rows x YES/NO arrays. No quote/expired IOC is zero capital deployed."""
    bid = np.round(f[f"exec_bid{delay}"].to_numpy(dtype=float), 5)
    ask = np.round(f[f"exec_ask{delay}"].to_numpy(dtype=float), 5)
    p = np.column_stack([ask, 1 - bid])
    eligible = np.isfinite(p) & (p > 0) & (p < 1)
    limit = np.round(np.column_stack([f.decision_ask, 1 - f.decision_bid]), 5)
    fills = eligible if entry == "cross" else eligible & (p <= limit + 1e-8)
    missing_exit = np.zeros_like(fills)
    if exit_ == "settle":
        sale = np.column_stack([f.y, 1 - f.y])
        exit_fee = 0
    else:
        sale = np.round(
            np.column_stack([f[f"exec_bid{delay + 2}"], 1 - f[f"exec_ask{delay + 2}"]]), 5
        )
        missing_exit = fills & ~np.isfinite(sale)
        sale = np.nan_to_num(sale, nan=0.0)
        exit_fee = fees(sale)
        fills = fills & (f.h.to_numpy()[:, None] > delay + 2)
        missing_exit &= fills
    cost = fees(p) + exit_fee
    return {
        "filled": fills,
        "net": np.where(fills, sale - p - cost, 0.0),
        "fees": np.where(fills, cost, 0.0),
        "stress": np.where(fills, sale - p - cost - 0.01 * (1 + (exit_ == "short")), 0.0),
        "missing_entry": ~eligible,
        "missing_exit": missing_exit,
        "entry_price": p,
        "sale": sale,
    }


def columns(method):
    if method == "tree-tape":
        return TAPE_FEATURES
    if method in ("tree-quote", "ridge-quote"):
        return QUOTE_FEATURES
    return QUOTE_FEATURES + FLOW_FEATURES + REF_FEATURES


def inputs(f, method):
    x = f[columns(method)].to_numpy(dtype=np.float32)
    cat = np.column_stack([(f.coin == a).to_numpy() for a in MARKET_PROFILES]).astype("float32")
    return np.column_stack([x, cat])


def estimator(method):
    if "ridge" in method:
        return make_pipeline(
            SimpleImputer(strategy="median", keep_empty_features=True, add_indicator=True),
            StandardScaler(),
            Ridge(alpha=2500.0 if method.endswith("strong") else 150.0, solver="cholesky"),
        )
    deep = method.endswith("-4")
    return HistGradientBoostingRegressor(
        max_iter=90 if deep else 65,
        learning_rate=0.06,
        max_leaf_nodes=15 if deep else 7,
        max_depth=4 if deep else (2 if method.endswith("-2") else 3),
        min_samples_leaf=220,
        max_bins=63,
        l2_regularization=25,
        early_stopping=False,
        random_state=2607,
    )


def buckets(f):
    return (
        f.h.to_numpy() * 100
        + f.metal.to_numpy() * 25
        + np.clip((f.mid.to_numpy() * 20).astype(int), 0, 19)
    )


def fit(method, all_train):
    train = (
        all_train[all_train.tape_last.notna()]
        if method == "tree-tape"
        else all_train[quoted(all_train)]
    )
    if method in ("market", "digital", "reversion"):
        return None
    if method == "bucket":
        keys = buckets(train)
        return np.bincount(keys, weights=train.y - train.mid, minlength=1200) / (
            80 + np.bincount(keys, minlength=1200)
        )
    x = inputs(train, method)
    if method.startswith("direct"):
        result = {}
        for exit_ in EXITS:
            use = np.ones(len(train), dtype=bool) if exit_ == "settle" else train.h.to_numpy() >= 5
            for entry in ENTRIES:
                y = execution(train, entry, exit_)["net"][use]
                if method == "direct-ridge":
                    result[entry, exit_] = estimator(method).fit(x[use], y)
                else:
                    result[entry, exit_] = [estimator(method).fit(x[use], y[:, s]) for s in (0, 1)]
        return result
    base = train.tape_last if method == "tree-tape" else train.mid
    return estimator(method).fit(x, train.y - base)


def predict(method, model, f):
    mid = f.mid.to_numpy()
    if method == "market":
        p = mid
    elif method == "bucket":
        p = mid + model[buckets(f)]
    elif method == "reversion":
        p = mid - 0.5 * f.change3.fillna(0).to_numpy()
    elif method == "digital":
        p = f.basis_digital.fillna(f.digital).fillna(f.mid).to_numpy()
    elif method.startswith("direct"):
        x = inputs(f, method)
        return {
            k: (
                v.predict(x)
                if method == "direct-ridge"
                else np.column_stack([reg.predict(x) for reg in v])
            )
            for k, v in model.items()
        }, None
    else:
        base = f.tape_last.to_numpy() if method == "tree-tape" else mid
        p = base + model.predict(inputs(f, method))
    p = np.clip(p, 0.001, 0.999)
    a = f.decision_ask.to_numpy()
    n = 1 - f.decision_bid.to_numpy()
    edges = np.column_stack([p - a - fees(a), 1 - p - n - fees(n)])
    return {(i, j): edges for i in ENTRIES for j in EXITS}, p


def side_choice(edges, direction):
    if direction == "both":
        return (edges[:, 1] > edges[:, 0]).astype(int)
    return np.full(len(edges), int(direction == "no"))


def grid(f, method, edges, ndays):
    results = []
    for h in HORIZONS:
        ix = np.flatnonzero(f.h.to_numpy() == h)
        sub = f.iloc[ix]
        idx = np.arange(len(sub))
        for entry, exit_ in itertools.product(ENTRIES, EXITS):
            if h == 3 and exit_ == "short":
                continue
            ev = edges[entry, exit_][ix]
            ex = execution(sub, entry, exit_)
            for direction in ("both", "yes", "no"):
                side = side_choice(ev, direction)
                score = ev[idx, side]
                pnl = ex["net"][idx, side]
                stress = ex["stress"][idx, side]
                fill = ex["filled"][idx, side]
                spreads = sub.spread.to_numpy()
                vol = sub.log_volume3.to_numpy()
                for sp, volume in itertools.product((0.02, 0.05, 0.10), (0, 100)):
                    base = (spreads <= sp + 1e-7) & (
                        (vol >= np.log1p(volume) - 1e-7) if volume else True
                    )
                    for threshold in (0.0, 0.01, 0.03, 0.06):
                        mask = base & (score > threshold + 1e-9)
                        results.append(
                            (
                                method,
                                h,
                                entry,
                                exit_,
                                threshold,
                                sp,
                                volume,
                                direction,
                                int(mask.sum()),
                                int(fill[mask].sum()),
                                pnl[mask].sum(),
                                stress[mask].sum() / ndays,
                            )
                        )
    return pd.DataFrame(results, columns=PARAMS + ["signals", "entries", "net", "stress_per_day"])


def select(root):
    # Prevent candidate selection from accessing a November decision or a late training label.
    panel = pd.read_parquet(root / "features.parquet", filters=[("ts", "<", TEST)])
    folds = []
    for k, (lo, hi) in enumerate(FOLDS):
        train = panel[(panel.ts < lo) & (panel.settled < lo)]
        val = panel[
            (panel.ts >= lo)
            & (panel.ts < hi)
            & (panel.settled < TEST)
            & panel.coin.isin(PRIMARY)
            & quoted(panel)
        ]
        pieces = []
        diagnostics = []
        for method in METHODS:
            model = fit(method, train)
            edges, prob = predict(method, model, val)
            if prob is not None:
                valid = np.isfinite(prob)
                y = val.y.to_numpy()[valid]
                p = np.clip(prob[valid], 1e-6, 1 - 1e-6)
                mid = val.mid.to_numpy()[valid]
                diagnostics.append(
                    {
                        "method": method,
                        "n": len(y),
                        "brier": float(np.mean((y - p) ** 2)),
                        "midpoint_brier": float(np.mean((y - mid) ** 2)),
                        "log_loss": float(-np.mean(y * np.log(p) + (1 - y) * np.log1p(-p))),
                    }
                )
            pieces.append(grid(val, method, edges, (hi - lo) / 86400))
            print("fold", k + 1, method, flush=True)
        out = pd.concat(pieces, ignore_index=True)
        out["fold"] = k + 1
        folds.append(out)
        store_frame(out, root / f"validation-{k + 1}.parquet")
        pd.DataFrame(diagnostics).to_csv(root / f"validation-forecasts-{k + 1}.csv", index=False)
    scored = pd.concat(folds)
    summary = scored.groupby(PARAMS, as_index=False).agg(
        worst=("stress_per_day", "min"),
        avg=("stress_per_day", "mean"),
        min_entries=("entries", "min"),
        validation_entries=("entries", "sum"),
        validation_net=("net", "sum"),
    )
    good = summary[summary.min_entries >= 20].sort_values(
        ["worst", "avg", *PARAMS], ascending=[False, False] + [True] * len(PARAMS)
    )
    if good.empty:
        raise ValueError("No policy meets the activity gate")
    best = good.iloc[0].to_dict()
    model = fit(best["method"], panel[panel.settled < TEST])
    joblib.dump(model, root / "frozen.joblib", compress=3)
    digest = hashlib.sha256((root / "frozen.joblib").read_bytes()).hexdigest()
    cfg = {
        "policy": best,
        "trials": len(summary),
        "activity_qualified": len(good),
        "methods": list(METHODS),
        "all_validation_folds_positive": int((good.worst > 0).sum()),
        "model_sha256": digest,
        "train_label_cutoff": TEST,
        "validation_folds": [[a, b] for a, b in FOLDS],
    }
    (root / "selection.json").write_text(json.dumps(cfg, indent=2) + "\n")
    good.to_csv(root / "ranked-policies.csv", index=False)
    print(json.dumps(cfg), flush=True)


def ledger(f, policy, edges, delay):
    h = int(policy["h"])
    use = (f.h == h).to_numpy()
    g = f[use].copy()
    ev = edges[policy["entry"], policy["exit"]][use]
    side = side_choice(ev, policy["direction"])
    i = np.arange(len(g))
    score = ev[i, side]
    take = (g.spread.to_numpy() <= policy["spread"] + 1e-7) & (score > policy["edge"] + 1e-9)
    if policy["volume"]:
        take &= g.log_volume3.to_numpy() >= np.log1p(policy["volume"]) - 1e-7
    ex = execution(g, policy["entry"], policy["exit"], delay)
    keep = ["ticker", "coin", "ts", "h", "decision_bid", "decision_ask", "y"]
    out = g[keep].copy()
    out["side"] = np.where(side == 0, "yes", "no")
    out["edge"] = score
    for key, arr in ex.items():
        out[key] = arr[i, side]
    return out[take].copy()


def metrics(orders, lo, hi):
    dates = np.arange(lo // 86400, (hi - 1) // 86400 + 1)
    by = orders.groupby(orders.ts // 86400)[["net", "stress"]].sum().reindex(dates, fill_value=0)
    returns = by.to_numpy()
    rng = np.random.default_rng(260726)
    # Non-circular moving blocks, joint across all assets; bootstrap the daily mean.
    starts = rng.integers(0, len(dates) - 2, size=(6000, int(np.ceil(len(dates) / 3))))
    idx = (starts[:, :, None] + np.arange(3)).reshape(6000, -1)[:, : len(dates)]
    ci = np.quantile(returns[idx].mean(axis=1), [0.025, 0.975], axis=0).T
    curve = np.r_[0, orders.groupby("ts").net.sum().sort_index().cumsum().values]
    return {
        "signals": len(orders),
        "entries": int(orders.filled.sum()),
        "missing_entry": int(orders.missing_entry.sum()),
        "missing_exit": int(orders.missing_exit.sum()),
        "net": round(float(orders.net.sum()), 4),
        "gross": round(float((orders.net + orders.fees).sum()), 4),
        "fees": round(float(orders.fees.sum()), 4),
        "stressed": round(float(orders.stress.sum()), 4),
        "drawdown": round(float(np.max(np.maximum.accumulate(curve) - curve)), 4),
        "positive_days": int((by.net > 0).sum()),
        "active_days": int(orders.loc[orders.filled, "ts"].floordiv(86400).nunique()),
        "days": len(dates),
        "daily_mean_ci": ci.round(4).tolist(),
        "per_asset": orders.groupby("coin")
        .agg(
            signals=("net", "size"),
            entries=("filled", "sum"),
            net=("net", "sum"),
            stressed=("stress", "sum"),
        )
        .round(4)
        .to_dict("index"),
    }


def score(root):
    selection = json.loads((root / "selection.json").read_text())
    policy = selection["policy"]
    if (
        hashlib.sha256((root / "frozen.joblib").read_bytes()).hexdigest()
        != selection["model_sha256"]
    ):
        raise ValueError("Frozen model digest mismatch")
    model = joblib.load(root / "frozen.joblib")
    f = pd.read_parquet(root / "features.parquet", filters=[("ts", ">=", TEST), ("ts", "<", END)])
    f = f[quoted(f)]
    edges, prob = predict(policy["method"], model, f)
    report = {}
    for delay in (1, 2):
        orders = ledger(f, policy, edges, delay)
        if orders.ticker.duplicated().any():
            raise ValueError("Multiple entries for one market")
        orders.to_csv(root / f"holdout-ledger-{delay}.csv", index=False)
        for name, which in (
            ("primary", orders.coin.isin(PRIMARY)),
            ("other", ~orders.coin.isin(PRIMARY)),
        ):
            report[f"{name}_{delay}m"] = metrics(orders[which], TEST, END)
    selected = (f.h == policy["h"]) & f.coin.isin(PRIMARY)
    report["primary_eligible"] = int(selected.sum())
    if prob is not None:
        valid = selected & np.isfinite(prob)
        y = f.y.to_numpy()[valid]
        report["forecasts"] = {}
        for name, p in (("candidate", prob[valid]), ("midpoint", f.mid.to_numpy()[valid])):
            p = np.clip(p, 0.000001, 0.999999)
            report["forecasts"][name] = {
                "n": len(y),
                "brier": float(np.mean((y - p) ** 2)),
                "log_loss": float(-np.mean(y * np.log(p) + (1 - y) * np.log1p(-p))),
            }
    (root / "holdout.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("task", choices=("select", "score"))
    p.add_argument("root", type=Path)
    a = p.parse_args()
    with threadpool_limits(limits=3):
        (select if a.task == "select" else score)(a.root)
