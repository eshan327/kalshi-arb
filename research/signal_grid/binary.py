"""Calibrate binary signals and directly estimate the value of submitting an order."""

import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd
from panel_search import fees
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.impute import SimpleImputer
from sklearn.linear_model import Ridge
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from threadpoolctl import threadpool_limits

from .checks import simultaneous
from .data import BINARY, PANEL, ROOT, TRANSFER, stamp, terms
from .ensembles import binary_edges

HORIZONS = (10, 5, 3)
FEATURES = (
    "mid",
    "confidence",
    "spread",
    "hour",
    "weekend",
    "move1",
    "move3",
    "from_open",
    "vol",
    "spread_change",
    "momentum_confidence",
    "spread_momentum",
    "flow",
    "flow3",
    "flow_change",
    "log_volume",
    "volume_shock",
    "vwap_gap",
    "impact",
    "absorption",
    "divergence",
    "peer_mid",
    "peer_move",
    "peer_flow",
    "relative_move",
    "relative_flow",
    "consensus",
    "last_outcome",
    "streak",
    "prior_error",
    "same_clock",
    "peer_streak",
    "flow_streak",
    "reversal_regime",
    "session_move",
)


def asof(history, when, field):
    if history.empty:
        return np.full(len(when), np.nan)
    times = history.index.to_numpy()
    loc = np.searchsorted(times, when, side="left") - 1
    out = history[field].to_numpy()[np.maximum(loc, 0)].astype(float)
    out[loc < 0] = np.nan
    return out


def imb(x, n):
    return np.divide(2 * x - n, n, out=np.full(len(n), np.nan), where=n > 0)


def make_frame(transfer=False, stop=None, replication=False):
    coins = TRANSFER if transfer else BINARY
    bounds = ("2026-11-01", "2026-11-27") if transfer else ("2026-03-18", "2026-07-13")
    if replication:
        bounds = ("2026-09-28", "2026-11-01")
    if stop:
        bounds = (bounds[0], stop)
    calendar = pd.date_range(
        pd.Timestamp(bounds[0]) - pd.Timedelta(days=1), pd.Timestamp(bounds[1]), inclusive="left"
    )
    days = [str(d.date()) for d in calendar]
    archive_days = [d for d in days if not transfer or d <= "2026-11-24"]
    all_terms = terms(coins)
    events = all_terms[
        all_terms.close_ts.between(stamp(bounds[0]), stamp(bounds[1]) - 1)
        & all_terms.close_ts.mod(14400).eq(0)
    ].copy()
    events["y"] = events.result.eq("yes").astype(int)
    if not (transfer or replication):
        dates = sorted(events.close_ts.floordiv(86400).unique())
        paths = [ROOT / "quotes" / f"{d}.parquet" for d in dates]
        q = pd.read_parquet(paths)
    else:
        paths = [PANEL / "official" / (d + ".parquet") for d in days]
        q = pd.read_parquet(
            paths,
            columns=["ticker", "end_period_ts", "yes_bid", "yes_ask"],
            filters=[("ticker", "in", events.ticker.tolist())],
        )
    flow_files = [str(PANEL / "flow" / (d + ".parquet")) for d in archive_days]
    with duckdb.connect() as db:
        db.register("sample", events[["ticker"]])
        flow = db.execute(
            "SELECT f.* FROM read_parquet(?) f SEMI JOIN sample USING(ticker)", [flow_files]
        ).df()
    if transfer and not replication:
        flow = pd.concat([flow, pd.read_parquet(ROOT / "transfer-flow.parquet")], ignore_index=True)
    q = q.set_index(["ticker", "end_period_ts"]).sort_index()
    flow = flow.set_index(["ticker", "end_period_ts"]).sort_index()
    tape = pd.read_parquet([ROOT / "prints" / (d + ".parquet") for d in archive_days])
    extra = ROOT / "transfer-prints.parquet"
    if transfer and not replication:
        tape = pd.concat([tape, pd.read_parquet(extra)])
    tape = tape.drop_duplicates().set_index(["ticker", "clock", "taker_side"]).sort_index()
    if q.index.has_duplicates or tape.index.has_duplicates or flow.index.has_duplicates:
        raise ValueError("Duplicate replay inputs")
    rows = []

    def lookup(df, at, field):
        return (
            df[field].reindex(pd.MultiIndex.from_arrays([events.ticker, at])).to_numpy(dtype=float)
        )

    def book(at):
        b = lookup(q, at, "yes_bid")
        a = lookup(q, at, "yes_ask")
        good = (b >= 0) & (b < a) & (a <= 1)
        return np.where(good, b, np.nan), np.where(good, a, np.nan)

    def mid(at):
        b, a = book(at)
        return (b + a) / 2

    for h in HORIZONS:
        f = events.copy()
        f["h"] = h
        t = f.close_ts - 60 * h
        f["ts"] = t

        b, a = book(t)
        m = (a + b) / 2
        f["mid"] = m
        f["spread"] = a - b
        f["confidence"] = abs(m - 0.5)
        f["hour"] = t // 3600 % 24
        f["weekend"] = ((t // 86400 + 3) % 7 >= 5).astype(float)
        f["move1"] = m - mid(t - 60)
        f["move3"] = m - mid(t - 180)
        f["from_open"] = m - mid(f.open_ts + 60)
        history = np.stack([mid(t - i * 60) for i in range(4)])
        f["vol"] = np.sqrt(np.mean(np.diff(history, axis=0) ** 2, axis=0))
        b0, a0 = book(t - 180)
        f["spread_change"] = a - b - (a0 - b0)
        f["momentum_confidence"] = f.move3 * (m - 0.5)
        f["spread_momentum"] = f.move3 * f.spread
        qty = np.stack([np.nan_to_num(lookup(flow, t - i * 60, "quantity")) for i in range(4)])
        buy = np.stack([np.nan_to_num(lookup(flow, t - i * 60, "yes_qty")) for i in range(4)])

        f["flow"] = imb(buy[0], qty[0])
        f["flow3"] = imb(buy[:3].sum(axis=0), qty[:3].sum(axis=0))
        f["flow_change"] = f.flow - imb(buy[1:].sum(axis=0), qty[1:].sum(axis=0))
        f["log_volume"] = np.log1p(qty[:3].sum(axis=0))
        f["volume_shock"] = np.log1p(qty[0]) - np.log1p(qty[1:].mean(axis=0))
        f["vwap_gap"] = lookup(flow, t, "trade_vwap") - m
        f["impact"] = f.move1 / (f.flow.abs() + 0.1)
        f["absorption"] = f.flow / (0.01 + f.move1.abs())
        f["divergence"] = f.move3 - f.flow3 * 0.1
        for raw, name in (("mid", "peer_mid"), ("move3", "peer_move"), ("flow3", "peer_flow")):
            group = f.groupby("ts")[raw]
            n = group.transform("count") - f[raw].notna().astype(int)
            f[name] = (group.transform("sum") - f[raw].fillna(0)) / n.replace(0, np.nan)
        f["relative_move"] = f.move3 - f.peer_move
        f["relative_flow"] = f.flow3 - f.peer_flow
        f["consensus"] = (f.peer_mid - 0.5) * (m - 0.5)
        for c, ix in f.groupby("coin").groups.items():
            hst = (
                all_terms[all_terms.coin == c]
                .sort_values(["settled_ts", "close_ts"])
                .set_index("settled_ts")
            )
            y = hst.result.eq("yes").astype(float)
            hst = hst.assign(last=y, streak=y.rolling(4).mean())
            f.loc[ix, "last_outcome"] = asof(hst, t.loc[ix], "last")
            f.loc[ix, "streak"] = asof(hst, t.loc[ix], "streak") - 0.5
            sampled = f.loc[ix].dropna(subset=["mid"]).sort_values("settled_ts").copy()
            sampled["error"] = (sampled.y - sampled.mid).rolling(12, min_periods=4).mean()
            f.loc[ix, "prior_error"] = asof(sampled.set_index("settled_ts"), t.loc[ix], "error")
            for hr, ii in f.loc[ix].groupby("hour").groups.items():
                hh = sampled[sampled.hour == hr].copy()
                hh["season"] = (hh.y - hh.mid).rolling(7, min_periods=3).mean()
                f.loc[ii, "same_clock"] = asof(hh.set_index("settled_ts"), t.loc[ii], "season")
        g = f.groupby("ts").streak
        f["peer_streak"] = (g.transform("sum") - f.streak) / (g.transform("count") - 1).replace(
            0, np.nan
        )
        f["flow_streak"] = f.streak * f.flow3
        f["reversal_regime"] = f.move3 / (f.vol + 0.01)
        f["session_move"] = f.move3 * np.cos(2 * np.pi * f.hour / 24)
        eb, ea = book(t + 60)
        for side, cap, offer in (("yes", a, ea), ("no", 1 - b, 1 - eb)):
            f["cap_" + side] = cap
            price = tape.price.reindex(
                pd.MultiIndex.from_arrays([f.ticker, t + 60, np.repeat(side, len(f))])
            ).to_numpy()
            if side == "no":
                price = 1 - price
            px = np.maximum(offer, price)
            fill = (px > 0) & (px < 1) & (px <= cap + 1e-9)
            f["price_" + side] = np.where(fill, px, np.nan)
            f["net_" + side] = np.where(
                fill, (f.y if side == "yes" else 1 - f.y) - px - fees(px), 0
            )
            f["stress_" + side] = f["net_" + side] - 0.01 * fill
        rows.append(f[(b > 0) & (a < 1)].copy())
    return pd.concat(rows, ignore_index=True)


def forecasts(train, test):
    y = train.y - train.mid

    def pb(f):
        return np.minimum((f.mid.to_numpy() * 5).astype(int), 4)

    for key in FEATURES:
        x = train[key]
        v = test[key]
        cuts = np.unique(x.dropna().quantile([0.25, 0.5, 0.75]).to_numpy())

        def bins(f, z, cuts):
            group = np.searchsorted(cuts, z, side="right")
            return pb(f) * 4 + group

        valid = x.notna()
        labels = bins(train, x, cuts)[valid]
        n = np.bincount(labels, minlength=20)
        total = np.bincount(labels, weights=y[valid], minlength=20)
        ids = bins(test, v, cuts)
        pred = np.where((n[ids] >= 25) & v.notna(), test.mid + total[ids] / (n[ids] + 50), np.nan)
        yield (
            key,
            pred - test.cap_yes - fees(test.cap_yes),
            1 - pred - test.cap_no - fees(test.cap_no),
        )
    field = list(FEATURES)
    for name, model in (
        (
            "ridge",
            make_pipeline(
                SimpleImputer(strategy="median", add_indicator=True),
                StandardScaler(),
                Ridge(alpha=50),
            ),
        ),
        (
            "boost",
            HistGradientBoostingRegressor(
                max_iter=60,
                max_leaf_nodes=7,
                min_samples_leaf=30,
                l2_regularization=5,
                random_state=1901,
                early_stopping=False,
            ),
        ),
    ):
        model.fit(train[field], y)
        prob = np.clip(test.mid + model.predict(test[field]), 0, 1)
        yield (
            name,
            prob - test.cap_yes - fees(test.cap_yes),
            1 - prob - test.cap_no - fees(test.cap_no),
        )
    sides = []
    for side in ("yes", "no"):
        mdl = HistGradientBoostingRegressor(
            max_iter=60,
            max_leaf_nodes=7,
            min_samples_leaf=30,
            l2_regularization=5,
            random_state=1901,
            early_stopping=False,
        )
        mdl.fit(train[field], train["stress_" + side])
        sides.append(mdl.predict(test[field]))
    yield "fill_value", *sides


def orders(f, edges, cut):
    yes, no = map(np.asarray, edges)
    choose = yes >= no
    purchase = (np.maximum(yes, no) >= cut) & np.isfinite(yes) & np.isfinite(no)
    g = f[["coin", "ticker", "ts", "close_ts", "h", "y"]].copy()
    g["side"] = np.where(choose, "yes", "no")
    for k in ("cap", "price", "net", "stress"):
        g[k] = np.where(choose, f[k + "_yes"], f[k + "_no"])
    return g[purchase]


def score(g, start, end):
    calendar = np.arange(stamp(start) // 86400, stamp(end) // 86400)
    daily = g.groupby(g.close_ts // 86400).stress.sum().reindex(calendar, fill_value=0).to_numpy()
    rng = np.random.default_rng(6501)
    n = len(daily)
    ix = (rng.integers(n - 2, size=(3000, int(np.ceil(n / 3)), 1)) + np.arange(3)).reshape(
        3000, -1
    )[:, :n]
    by = g.groupby("coin").stress.sum()
    return {
        "orders": len(g),
        "fills": int(g.price.notna().sum()),
        "days": g.loc[g.price.notna(), "close_ts"].floordiv(86400).nunique(),
        "net": g.net.sum(),
        "stress": g.stress.sum(),
        "ex_top": by.sum() - by.max() if len(by) else 0,
        "ci": np.quantile(daily[ix].mean(1), [0.025, 0.975]).tolist(),
        "first_half": daily[: n // 2].sum(),
        "second_half": daily[n // 2 :].sum(),
        "by_asset": by.to_dict(),
    }


def candidates(train, test, combined):
    base = forecasts(train, test)
    return binary_edges(base) if combined else base


def select(combined=False):
    prefix = "blend" if combined else "binary"
    frame = make_frame(stop="2026-06-01")
    rows = []
    with threadpool_limits(limits=1):
        for h, f in frame.groupby("h"):
            train = f[
                (f.settled_ts < stamp("2026-05-01") - 600) & (f.close_ts < stamp("2026-05-01"))
            ]
            val = f[f.close_ts.between(stamp("2026-05-01"), stamp("2026-06-01") - 1)]
            for name, yes, no in candidates(train, val, combined):
                for cut in (0, 0.02, 0.05):
                    g = orders(val, (yes, no), cut)
                    r = score(g, "2026-05-01", "2026-06-01")
                    rows.append(
                        {
                            "signal": name,
                            "h": h,
                            "cut": cut,
                            **{k: r[k] for k in ("fills", "orders", "stress", "net", "days")},
                        }
                    )
    grid = pd.DataFrame(rows)
    grid["qualified"] = (grid.fills >= 20) & (grid.days >= 5)
    grid = grid.sort_values(
        ["qualified", "stress", "signal", "h", "cut"], ascending=[False, False, True, True, True]
    )
    grid.to_csv(ROOT / f"{prefix}-trials.csv", index=False)
    r = grid.iloc[0]
    return {
        "signal": r.signal,
        "h": int(r.h),
        "cut": float(r.cut),
        "trials": len(grid),
        "active_trials": int(grid.qualified.sum()),
        "validation_stress": float(r.stress),
        "validation_fills": int(r.fills),
    }


def evaluate(replication=False, combined=False):
    prefix = "blend" if combined else "binary"
    lock = json.loads(Path(__file__).with_name("selection.json").read_text())[prefix]
    frame = make_frame(stop="2026-06-01") if replication else make_frame()
    train = frame[
        (frame.settled_ts < stamp("2026-05-01") - 600) & (frame.close_ts < stamp("2026-05-01"))
    ]
    results = {}
    windows = (
        [("october", make_frame(replication=True), "2026-10-05", "2026-11-01")]
        if replication
        else [
            ("crypto", frame, "2026-06-01", "2026-07-13"),
            ("transfer", make_frame(True), "2026-11-01", "2026-11-27"),
        ]
    )
    if combined:
        windows.append(("october", make_frame(replication=True), "2026-10-05", "2026-11-01"))
    for name, g, start, end in windows:
        g = g[g.close_ts.between(stamp(start), stamp(end) - 1)]
        ledgers = []
        secondary = []
        daily = {}
        dates = np.arange(stamp(start) // 86400, stamp(end) // 86400)
        for h, v in g.groupby("h"):
            rules = [r for r in lock["secondary"] if r["h"] == h]
            if h == lock["h"] and not any(
                r["signal"] == lock["signal"] and r["cut"] == lock["cut"] for r in rules
            ):
                rules.append(lock)
            with threadpool_limits(limits=1):
                for family, yes, no in candidates(train[train.h == h], v, combined):
                    for r in (r for r in rules if r["signal"] == family):
                        o = orders(v, (yes, no), r["cut"])
                        key = f"{family}/{h}/{r['cut']}"
                        if replication and key not in lock["replication"]:
                            continue
                        if replication:
                            ledgers.append(o.assign(rule=key))
                        sc = score(o, start, end)
                        if (family, h, r["cut"]) == (lock["signal"], lock["h"], lock["cut"]):
                            o.to_csv(ROOT / f"{prefix}-{name}-orders.csv", index=False)
                            results[name] = {"eligible": len(v), **sc}
                        daily[key] = (
                            o.groupby(o.close_ts // 86400)
                            .stress.sum()
                            .reindex(dates, fill_value=0)
                            .to_numpy()
                        )
                        secondary.append({"rule": key, **sc})
        if replication and set(daily) != set(lock["replication"]):
            raise ValueError("Missing frozen replication rules")
        if replication:
            pd.concat(ledgers, ignore_index=True).to_csv(
                ROOT / "binary-october-orders.csv", index=False
            )
        lo = simultaneous(daily, 3)
        for r in secondary:
            r["simultaneous_daily_lower"] = lo[r["rule"]]
        results[name + "_secondary"] = secondary
        pd.DataFrame(daily, index=dates).rename_axis("utc_day").to_csv(
            ROOT / f"{prefix}-{name}-secondary-daily.csv"
        )
    (
        ROOT / ("binary-october-results.json" if replication else f"{prefix}-results.json")
    ).write_text(json.dumps(results, indent=2) + "\n")


def commodity_confirmation():
    lock = json.loads(Path(__file__).with_name("selection.json").read_text())["blend"][
        "commodity_replication"
    ]
    frame = make_frame(stop="2026-05-01")
    g = make_frame(transfer=True, replication=True)
    g = g[g.close_ts >= stamp("2026-10-05")]
    out = []
    with threadpool_limits(limits=1):
        for rule in lock:
            name, h, cut = rule.split("/")
            train = frame[(frame.h == int(h)) & (frame.settled_ts < stamp("2026-05-01") - 600)]
            v = g[g.h == int(h)]
            for n, yes, no in candidates(train, v, True):
                if n != name:
                    continue
                o = orders(v, (yes, no), float(cut))
                o.to_csv(ROOT / "blend-commodity-october-orders.csv", index=False)
                out.append({"rule": rule, **score(o, "2026-10-05", "2026-11-01")})
    (ROOT / "blend-commodity-october-results.json").write_text(json.dumps(out, indent=2) + "\n")
