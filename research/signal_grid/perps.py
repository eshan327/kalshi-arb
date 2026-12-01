"""Rank directional and market-neutral Perps signals on independent calendar folds."""

import hashlib
import itertools
import json
from pathlib import Path

import numpy as np
import pandas as pd

from .checks import simultaneous
from .context import context_signals
from .data import EXTRA, PERPS, ROOT, stamp
from .ensembles import portfolios
from .forecasts import forecasts
from .liquidation import reconcile, terminal_inputs

DAY = 86400
LOTS = np.array([0.001, 0.001, 1.0, 1.0, 1.0, 0.01, 0.1, 0.1])
PERIODS = {
    "diagnostic": ("2022-01-01", "2023-12-31"),
    "v24": ("2024-01-01", "2024-12-31"),
    "v25": ("2025-01-01", "2025-12-31"),
    "test": ("2026-01-01", "2026-10-31"),
    "kalshi": ("2026-07-01", "2026-10-31"),
}


def panel(coins=PERPS, first="2021-10-01"):
    by = {
        c: pd.concat([pd.read_parquet(p) for p in sorted((ROOT / "perps" / c).glob("*.parquet"))])
        .set_index("day")
        .sort_index()
        for c in coins
    }
    index = np.arange(stamp(first), stamp("2026-11-01"), DAY)
    fund = {c: pd.read_parquet(ROOT / "funding" / c).sort_values("ts") for c in coins}
    for c, f in fund.items():
        if f.ts.duplicated().any() or f.ts.diff().max() > 43200:
            raise ValueError(f"Incomplete funding for {c}")
    return {
        k: pd.DataFrame({c: g[k] for c, g in by.items()}).reindex(index)
        for k in next(iter(by.values())).columns
    }


def signals(d):
    ok = d["minutes"].eq(1440)
    p = d["close"].where(ok)
    lp = np.log(p)
    r = lp.diff()
    flow = (2 * d["buy"] / d["notional"] - 1).where(ok)
    rv = np.sqrt(d["rv"]).where(ok)

    def centered(x):
        return x.sub(x.mean(axis=1), axis=0)

    volshock = np.log(d["notional"] / d["notional"].rolling(28).median()).where(ok)
    breadth = (r > 0).mean(axis=1) - 0.5
    out = {}
    for n in (1, 3, 7, 14, 28, 56):
        mom = lp.diff(n)
        risk = r.rolling(max(7, n)).std().replace(0, np.nan)
        out[f"trend{n}"] = mom
        out[f"risk_scaled{n}"] = mom / risk
        out[f"relative{n}"] = centered(mom)
        out[f"btc_residual{n}"] = mom.sub(mom.BTC, axis=0)
        out[f"flow{n}"] = flow.rolling(n).mean()
        out[f"carry{n}"] = -d["rate"].rolling(n).sum()
        out[f"carry_trend{n}"] = centered(mom).rank(axis=1, pct=True) - d["rate"].rolling(
            n
        ).sum().rank(axis=1, pct=True)
        out[f"price_flow_divergence{n}"] = centered(mom).rank(axis=1, pct=True) - flow.rolling(
            n
        ).mean().rank(axis=1, pct=True)
        lo = d["low"].where(ok).rolling(n).min()
        hi = d["high"].where(ok).rolling(n).max()
        out[f"range{n}"] = 2 * (p - lo) / (hi - lo).replace(0, np.nan) - 1
        out[f"breakout{n}"] = (p > hi.shift()).astype(float) - (p < lo.shift()).astype(float)
        out[f"breadth{n}"] = r * 0 + breadth.rolling(n).mean().to_numpy()[:, None]
        out[f"volume_trend{n}"] = mom.where(volshock > 0, 0)
    out.update(
        {
            "pullback": -r.where(np.sign(r) != np.sign(lp.diff(28)), 0),
            "trend_acceleration": lp.diff(7) - lp.diff(28) / 4,
            "lead_btc": r * 0 + r.BTC.to_numpy()[:, None],
            "btc_lag_gap": r.sub(r.BTC, axis=0),
            "flow_shock": flow - flow.rolling(14).mean(),
            "price_impact": r / (flow.abs() + 0.05),
            "flow_absorption": flow.where(r.abs() < r.abs().rolling(14).median(), 0),
            "turnover": centered(volshock),
            "liquidity": centered(np.log(d["notional"])),
            "crowded_trend": r.where(np.sign(r) == np.sign(d["rate"]), 0),
            "volatility": centered(rv),
            "vol_expansion": rv / rv.rolling(28).mean() - 1,
            "downside_asymmetry": d["down"] / d["rv"].replace(0, np.nan) - 0.5,
            "vol_trend": lp.diff(7).where(rv > rv.rolling(28).mean(), 0),
            "session_asia": np.log(d["close6"] / d["open"]),
            "session_europe": np.log(d["close12"] / d["close6"]),
            "session_us": np.log(d["close18"] / d["close12"]),
            "session_late": np.log(p / d["close18"]),
            "overnight_reversal": np.log(p / d["close18"]) - np.log(d["close6"] / d["open"]),
            "weekday": sum(r.shift(7 * i - 1) for i in range(1, 9)) / 8,
            "size_per_trade": centered(np.log(d["notional"] / d["prints"])),
            "trend_agreement": sum(np.sign(lp.diff(n)) for n in (1, 7, 28)) / 3,
            "stress_rebound": -r.where((rv > 1.5 * rv.rolling(28).median()) & (r < 0), 0),
        }
    )
    out.update(context_signals(d))
    return {
        name: s.where(ok).replace([np.inf, -np.inf], np.nan).shift(1) for name, s in out.items()
    }


def weights(s, style, sign):
    if style == "portfolio":
        return s
    if style in ("neutral", "balanced"):
        v = s.rank(axis=1, method="average")
        v = v.sub(v.mean(axis=1), axis=0)
        v = v.where(s.nunique(axis=1) >= 2, 0, axis=0)
    else:
        v = np.sign(s)
    norm = v.abs().sum(axis=1).replace(0, np.nan)
    w = (sign * v.div(norm, axis=0)).fillna(0).clip(-0.25, 0.25)
    if style == "balanced":
        longs, shorts = w.clip(lower=0), -w.clip(upper=0)
        left, right = longs.sum(axis=1), shorts.sum(axis=1)
        matched = np.minimum(left, right)
        w = longs.mul(matched.div(left.replace(0, np.nan)), axis=0).fillna(0) - shorts.mul(
            matched.div(right.replace(0, np.nan)), axis=0
        ).fillna(0)
    return w


def feeds(d, period, coins=PERPS, lots=LOTS):
    start, end = PERIODS[period] if isinstance(period, str) else period
    idx = d["arrival"].loc[stamp(start) : stamp(end)].index

    def get(k):
        return d[k].loc[idx].to_numpy(float)

    mid = get("arrival")
    bid = get("bid")
    ask = get("offer")
    if not np.isfinite(np.array([mid, bid, ask])).all() or (mid <= 0).any():
        raise ValueError(f"Missing arrival {period}")
    terminal = [pd.read_parquet(ROOT / "terminal" / c / (end + ".parquet")).iloc[0] for c in coins]

    def last(k):
        return np.array([x[k] for x in terminal])

    nxt = np.vstack([mid[1:], last("open")])
    before = get("before")
    fund = get("cash") - before + np.vstack([before[1:], np.zeros(len(coins))])
    return {
        "idx": idx,
        "mid": mid,
        "nxt": nxt,
        "bid": bid,
        "ask": ask,
        "buy": get("buyvol"),
        "sell": get("sellvol"),
        "fund": fund,
        "lastbid": last("low"),
        "lastask": last("high"),
        "lastbuy": last("buy"),
        "lastsell": last("volume") - last("buy"),
        "sizing": d["close"].shift().loc[idx].to_numpy(),
        "lot": lots,
        "assets": coins,
        "beta": nxt[:, 0] / mid[:, 0] - 1,
    }


def replay(w, f):
    mid = f["mid"]
    lot = f["lot"]
    target = np.sign(w) * np.floor(np.abs(w) * 1000 / f["sizing"] / lot) * lot
    delta = np.diff(target, axis=0, prepend=np.zeros((1, w.shape[1])))
    buy = np.floor(f["buy"] / lot) * lot
    sell = np.floor(f["sell"] / lot) * lot
    capped = (delta > buy + 1e-8) | (delta < -sell - 1e-8)
    if capped.any():
        old = np.zeros(w.shape[1])
        arr = []
        for i, wanted in enumerate(target):
            x = np.clip(wanted - old, -sell[i], buy[i])
            arr.append(x)
            old = old + x
        delta = np.array(arr)
    q = np.cumsum(delta, axis=0)
    px = np.where(delta >= 0, f["ask"], f["bid"])
    n = abs(delta) * px
    impact = delta * (px - mid)
    funding = -q * f["fund"]
    gross = q * (f["nxt"] - mid) + funding - impact
    end = np.clip(-q[-1], -np.floor(f["lastsell"] / lot) * lot, np.floor(f["lastbuy"] / lot) * lot)
    exitpx = np.where(end >= 0, f["lastask"], f["lastbid"])
    gross[-1] -= end * (exitpx - f["nxt"][-1])
    n[-1] += abs(end) * exitpx
    net = gross - 0.0012 * n
    stress = net - 0.0005 * n
    return {
        "stress": stress,
        "net": net,
        "fees": 0.0012 * n,
        "funding": funding,
        "traded": n.sum(axis=1) > 1e-8,
        "residual": float(np.abs(q[-1] + end).dot(f["nxt"][-1])),
        "gross_exposure": (abs(q) * mid).sum(axis=1),
        "net_exposure": (q * mid).sum(axis=1),
        "q": q,
        "delta": delta,
        "price": px,
        "terminal_delta": end,
        "terminal_price": exitpx,
    }


def summary(o, coins=PERPS):
    pnl = o["stress"].sum(axis=1)
    by = o["stress"].sum(axis=0)
    return {
        "net": float(o["net"].sum()),
        "stress": float(pnl.sum()),
        "traded": int(o["traded"].sum()),
        "ex_best": float(by.sum() - by.max()),
        "top": coins[by.argmax()],
        "residual": o["residual"],
    }


def detail(name, period, o, f):
    coins = f.get("assets", PERPS)
    pnl = o["stress"].sum(axis=1)
    x = f["beta"]
    n = len(x)
    beta = np.cov(pnl, x)[0, 1] / x.var(ddof=1)
    adj = pnl - beta * x
    rng = np.random.default_rng(4206)
    ix = (rng.integers(n - 6, size=(3000, int(np.ceil(n / 7)), 1)) + np.arange(7)).reshape(
        3000, -1
    )[:, :n]
    by = o["stress"].sum(axis=0)
    extra = {
        "mean_daily_95": np.quantile(pnl[ix].mean(1), [0.025, 0.975]).tolist(),
        "beta_dollars": beta,
        "beta_adjusted_daily_95": np.quantile(adj[ix].mean(1), [0.025, 0.975]).tolist(),
        "first_half": pnl[: n // 2].sum(),
        "second_half": pnl[n // 2 :].sum(),
        "by_asset": dict(zip(coins, by, strict=False)),
        "max_gross": o["gross_exposure"].max(),
        "average_net_exposure": o["net_exposure"].mean(),
        "funding": o["funding"].sum(),
        "fees": o["fees"].sum(),
    }
    rows = pd.DataFrame(
        {
            "day": pd.to_datetime(f["idx"], unit="s", utc=True),
            "pnl": pnl,
            "market_return": x,
            "net_exposure": o["net_exposure"],
            "gross": o["gross_exposure"],
        }
    )
    rows.to_csv(ROOT / f"perps-{period}-{name}.csv", index=False)
    asset = pd.DataFrame(
        {
            "ts": np.repeat(f["idx"], len(coins)),
            "coin": np.tile(coins, n),
            **{
                s: o[k].reshape(-1)
                for s, k in [
                    ("position", "q"),
                    ("change", "delta"),
                    ("execution_price", "price"),
                    ("funding", "funding"),
                    ("fees", "fees"),
                    ("net", "net"),
                    ("stress", "stress"),
                ]
            },
        }
    )
    asset["terminal_change"] = 0.0
    asset["terminal_price"] = np.nan
    asset.loc[asset.index[-len(coins) :], "terminal_change"] = o["terminal_delta"]
    asset.loc[asset.index[-len(coins) :], "terminal_price"] = o["terminal_price"]
    asset.to_csv(ROOT / f"perps-{period}-{name}-legs.csv", index=False)
    return {**summary(o, coins), **extra}


def candidate_signals(d, group, keep=None):
    if group == "learned":
        return forecasts(d)
    base = signals(d)
    if group != "portfolio":
        return base
    ml = forecasts(d)
    sleeves = {
        name: weights(base[signal], style, sign)
        for name, signal, style, sign in (
            ("trend", "trend56", "directional", 1),
            ("reversal", "btc_residual28", "directional", -1),
            ("carry", "carry14", "balanced", 1),
            ("iv", "BTC_iv_shock", "directional", 1),
            ("flow", "flow7", "balanced", 1),
            ("divergence", "price_flow_divergence7", "balanced", 1),
        )
    }
    sleeves["learned"] = (
        weights(ml["ridge_total_7d_0bp"], "directional", 1)
        + weights(ml["boost_total_7d_0bp"], "directional", 1)
    ) / 2
    return portfolios(sleeves, d["close"], keep)


def selection(group="perps"):
    d = panel()
    sig = candidate_signals(d, group)
    periods = ["diagnostic", "v24", "v25"]
    ff = {p: feeds(d, p) for p in periods}
    rows = []
    for name, s in sig.items():
        styles = {
            "perps": ("directional", "neutral"),
            "portfolio": ("portfolio",),
            "learned": ("directional", "balanced"),
            "balanced": ("balanced",),
        }
        for style in styles[group]:
            if style in ("neutral", "balanced") and s.nunique(axis=1).max() < 2:
                continue
            for sign in (1,) if group in ("learned", "portfolio") else (1, -1):
                w = weights(s, style, sign)
                r = {"signal": name, "style": style, "sign": sign}
                r["validation_weights_sha256"] = hashlib.sha256(
                    w.loc[stamp("2024-01-01") : stamp("2025-12-31")].to_numpy().round(8).tobytes()
                ).hexdigest()
                for p in periods:
                    o = replay(w.loc[ff[p]["idx"]].to_numpy(), ff[p])
                    r.update({p + "_" + k: v for k, v in summary(o).items()})
                rows.append(r)
    a = pd.DataFrame(rows)
    a["rank_score"] = a[["v24_stress", "v25_stress"]].min(axis=1)
    a["qualified"] = (
        (a.rank_score > 0)
        & (a[["v24_traded", "v25_traded"]].min(axis=1) >= 10)
        & (a[["v24_residual", "v25_residual"]].max(axis=1) < 0.01)
    )
    a = a.sort_values(
        ["qualified", "rank_score", "signal", "style", "sign"],
        ascending=[False, False, True, True, False],
    )
    a.to_csv(ROOT / f"{group}-trials.csv", index=False)
    row = a.iloc[0]
    return {
        "signal": row.signal,
        "style": row["style"],
        "sign": int(row.sign),
        "trials": len(a),
        "passed_validation": int(a.qualified.sum()),
        "unique_validation_portfolios": int(a.validation_weights_sha256.nunique()),
        "v24": float(row.v24_stress),
        "v25": float(row.v25_stress),
    }


def transfer_feed(d, dates=None):
    start, end = PERIODS["kalshi"] if dates is None else dates
    idx = d["close"].loc[stamp(start) : stamp(end)].index
    raw = pd.concat([pd.read_parquet(p) for p in sorted((ROOT / "kalshi").glob("*.parquet"))])
    clocks = list(idx + 60) + [idx[-1] + 86340]

    def mat(k):
        return raw.pivot(index="ts", columns="coin", values=k).reindex(index=clocks, columns=PERPS)

    sizes = np.array(
        [
            float(json.loads(Path("output/hedged-funding/universe.json").read_text())[c]["size"])
            for c in PERPS
        ]
    )
    # Unlisted contracts have zero capacity. Prior external levels only mark zero inventory before first listing.
    previous = d["close"].shift().reindex([t // 86400 * 86400 for t in clocks]).to_numpy() * sizes
    mid = mat("mid").ffill().fillna(pd.DataFrame(previous, index=clocks, columns=PERPS))
    funds = []
    gaps = {}
    gap_rows = []
    for c in PERPS:
        a = (
            pd.read_parquet(Path("output/hedged-funding/funding") / f"{c}.parquet")
            .set_index("ts")
            .sort_index()
        )
        gaps[c] = int(
            np.diff(np.r_[clocks[0], a.loc[clocks[0] + 1 : clocks[-1]].index, clocks[-1]]).max()
        )
        gap_rows.append(
            [
                np.diff(np.r_[l, a.loc[l + 1 : r].index, r]).max() > 43200
                for l, r in itertools.pairwise(clocks)
            ]
        )
        funds.append(
            [
                float((g.rate * g.mark).sum())
                for l, r in itertools.pairwise(clocks)
                for g in [a.loc[l + 1 : r]]
            ]
        )

    def get(k):
        return mat(k).fillna(mid).to_numpy()

    fv = {
        "idx": idx,
        "mid": mid.to_numpy()[:-1],
        "nxt": mid.to_numpy()[1:],
        "bid": get("bid")[:-1],
        "ask": get("ask")[:-1],
        "buy": mat("ask_lots").fillna(0).to_numpy()[:-1],
        "sell": mat("bid_lots").fillna(0).to_numpy()[:-1],
        "fund": np.array(funds).T,
        "lastbid": get("bid")[-1],
        "lastask": get("ask")[-1],
        "lastbuy": mat("ask_lots").fillna(0).to_numpy()[-1],
        "lastsell": mat("bid_lots").fillna(0).to_numpy()[-1],
        "sizing": d["close"].shift().loc[idx].to_numpy() * sizes,
        "lot": np.ones(len(PERPS)),
        "beta": mid.to_numpy()[1:, 0] / mid.to_numpy()[:-1, 0] - 1,
    }
    fv["gap"] = np.asarray(gap_rows).T
    return fv, {
        "missing_asset_clocks": int(mat("mid").isna().sum().sum()),
        "max_funding_gap_s": gaps,
    }


def evaluate(group="perps"):
    lock = json.loads(Path(__file__).with_name("selection.json").read_text())[group]
    d = panel()
    all_signals = candidate_signals(d, group, {r["signal"] for r in [*lock["secondary"], lock]})
    w = weights(all_signals[lock["signal"]], lock["style"], lock["sign"])
    results = {}
    for period in ("test", "kalshi"):
        f, qa = (feeds(d, period), {}) if period == "test" else transfer_feed(d)
        market = terminal_inputs(period)
        label = group + "-" + period if group != "perps" else period
        for name, ww in (
            ("winner", w.loc[f["idx"]].to_numpy()),
            ("long", np.ones_like(f["mid"]) / len(PERPS)),
        ):
            o = reconcile(replay(ww, f), f, market)
            pd.DataFrame(o["late_fills"]).to_csv(
                ROOT / f"perps-{label}-{name}-late.csv", index=False
            )
            results[period + "_" + name] = {
                **detail(name, label, o, f),
                **qa,
                "timed_residual": o["timed_residual"],
                "late_funding_unverified": o["late_funding_unverified"],
                "held_funding_gaps": int(((abs(o["q"]) > 1e-8) & f.get("gap", False)).sum()),
            }
        secondary = []
        daily = {}
        adjusted = {}
        for rule in lock["secondary"]:
            key = f"{rule['signal']}/{rule['style']}/{rule['sign']}"
            ww = (
                weights(all_signals[rule["signal"]], rule["style"], rule["sign"])
                .loc[f["idx"]]
                .to_numpy()
            )
            o = reconcile(replay(ww, f), f, market)
            pnl = o["stress"].sum(axis=1)
            daily[key] = pnl
            x = f["beta"]
            adjusted[key] = pnl - np.cov(pnl, x)[0, 1] / x.var(ddof=1) * x
            secondary.append(
                dict(
                    rule=key,
                    **summary(o),
                    timed_residual=o["timed_residual"],
                    late_funding_unverified=o["late_funding_unverified"],
                    first=pnl[: len(pnl) // 2].sum(),
                    second=pnl[len(pnl) // 2 :].sum(),
                    held_funding_gaps=int(((abs(o["q"]) > 1e-8) & f.get("gap", False)).sum()),
                )
            )
        lo = simultaneous(daily, 7)
        blo = simultaneous(adjusted, 7)
        for row in secondary:
            row.update(simultaneous_daily_lower=lo[row["rule"]], adjusted_lower=blo[row["rule"]])
        results[period + "_secondary"] = secondary
        pd.DataFrame(daily, index=f["idx"]).rename_axis("utc_day").to_csv(
            ROOT / f"perps-{label}-secondary-daily.csv"
        )
    (ROOT / f"{group}-results.json").write_text(json.dumps(results, indent=2) + "\n")


def replicate():
    d = panel(EXTRA, first="2022-10-01")
    btc = panel()
    price = np.log(d["close"].where(d["minutes"].eq(1440)))
    btc_close = np.log(btc["close"].BTC.where(btc["minutes"].BTC.eq(1440)))
    rules = {
        "trend56": price.diff(56),
        "relative28": -price.diff(28).sub(btc_close.diff(28), axis=0),
        "long": price**0,
    }
    out = {}
    daily = {}
    assets = {}
    beta_series = {}
    for year, end in (
        (2023, "2023-12-31"),
        (2024, "2024-12-31"),
        (2025, "2025-12-31"),
        (2026, "2026-10-31"),
    ):
        dates = (f"{year}-01-01", end)
        f = feeds(d, dates, coins=EXTRA, lots=np.ones(len(EXTRA)))
        f["beta"] = feeds(btc, dates)["beta"]
        market = terminal_inputs("binance", EXTRA, stamp(end) + DAY)
        beta_series[year] = f["beta"]
        for name, sig in rules.items():
            w = weights(sig.shift(), "directional", 1).loc[f["idx"]].to_numpy()
            o = reconcile(replay(w, f), f, market)
            out[f"{year}_{name}"] = {
                **detail(name, f"replication-{year}", o, f),
                "timed_residual": o["timed_residual"],
                "late_funding_unverified": o["late_funding_unverified"],
            }
            assets[(year, name)] = o["stress"].sum(axis=0)
            pd.DataFrame(o["late_fills"]).to_csv(
                ROOT / f"perps-replication-{year}-{name}-late.csv", index=False
            )
            daily[f"{year}_{name}"] = o["stress"].sum(axis=1)
    for name in rules:
        series = np.concatenate([daily[f"{y}_{name}"] for y in (2023, 2024, 2025, 2026)])
        mkt = np.concatenate(list(beta_series.values()))
        by = sum(assets[(y, name)] for y in beta_series)
        adj = series - np.cov(series, mkt)[0, 1] / mkt.var(ddof=1) * mkt
        equity = np.r_[0, np.cumsum(series)]
        out[name + "_all"] = {
            "stress": float(series.sum()),
            "daily_lower": simultaneous({name: series}, 7)[name],
            "beta_adjusted_lower": simultaneous({name: adj}, 7)[name],
            "ex_best": float(by.sum() - by.max()),
            "by_asset": dict(zip(EXTRA, by, strict=False)),
            "drawdown": float(np.max(np.maximum.accumulate(equity) - equity)),
            "days": len(series),
        }
    (ROOT / "replication-results.json").write_text(json.dumps(out, indent=2) + "\n")
