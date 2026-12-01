"""Fit the four validation-ranked return forecasts and vote on direction."""

import numpy as np
import pandas as pd
from signal_grid.data import stamp
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.impute import SimpleImputer
from sklearn.linear_model import HuberRegressor, LogisticRegression, Ridge
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from threadpoolctl import threadpool_limits

DAY = 86400
TRAIN_START = stamp("2022-01-01")
TRAIN_END = stamp("2024-01-01")
FUNDING_FEATURES = ("relative.carry", "relative.crowding")


def feature_set(d):
    valid = d["minutes"].eq(1440)
    close = d["close"].where(valid)
    p = np.log(close)
    r = p.diff()
    flow = (2 * d["buy"] / d["notional"] - 1).where(valid)
    rv = np.sqrt(d["rv"].where(valid))
    hl = np.log(d["high"] / d["low"]).where(valid)
    risk = r.rolling(28).std().clip(lower=0.001)

    def median(x, n=28):
        return x.rolling(n).median().replace(0, np.nan)

    ret_btc = r.BTC
    beta = r.rolling(60).cov(ret_btc).div(ret_btc.rolling(60).var(), axis=0)
    resid = r - beta.shift().mul(ret_btc, axis=0)
    liq = r.abs() / d["notional"]
    volume = np.log(d["notional"] / median(d["notional"]))
    days = (7, 28, 56, 84)
    features = {}
    for h in days:
        features[f"price.ret_{h}"] = p.diff(h) / (risk * np.sqrt(h))
        features[f"price.path_{h}"] = p.diff(h) / r.abs().rolling(h).sum()
        features[f"price.ema_{h}"] = (
            p - p.ewm(span=h, min_periods=h, adjust=False).mean()
        ) / (risk * np.sqrt(h))
    features.update(
        {
            "price.pullback": -r / risk,
            "price.acceleration": p.diff(7) / 7 / risk - p.diff(28) / 28 / risk,
            "price.range_loc": 2
            * (close - d["low"].rolling(28).min())
            / (d["high"].rolling(28).max() - d["low"].rolling(28).min())
            - 1,
            "risk.daily_vol": risk,
            "risk.vol_shock": rv / median(rv) - 1,
            "risk.upside": 0.5 - d["down"] / d["rv"],
            "risk.skew": r.rolling(28).skew(),
            "risk.variance_ratio": p.diff(7).rolling(28).var()
            / (7 * r.rolling(28).var())
            - 1,
            "risk.autocorr": r.rolling(28).corr(r.shift()),
            "risk.range_jump": hl / median(hl) - 1,
            "risk.drawdown": p - p.rolling(56).max(),
            "risk.amihud": np.log(liq.where(liq > 0) / median(liq)),
            "risk.trade_size": np.log(
                (d["notional"] / d["prints"]) / median(d["notional"] / d["prints"])
            ),
            "flow.volume": volume,
            "flow.taker": flow,
            "flow.taker_7": flow.rolling(7).mean(),
            "flow.vwap": np.log(close / (d["notional"] / d["volume"])).div(risk),
            "flow.location": (2 * close - d["high"] - d["low"])
            / (d["high"] - d["low"]),
            "flow.absorption": flow - (r / risk).clip(-3, 3) / 3,
            "flow.first": np.log(d["close6"] / d["open"]) / risk,
            "flow.europe": np.log(d["close12"] / d["close6"]) / risk,
            "flow.us": np.log(d["close18"] / d["close12"]) / risk,
            "flow.last": np.log(close / d["close18"]) / risk,
            "flow.volume_return": volume.clip(-3, 3) * r / risk,
            "relative.beta": beta,
            "relative.residual": resid.rolling(28).sum() / risk / np.sqrt(28),
            "relative.lead": r * 0 + r.BTC.shift().to_numpy()[:, None],
            "relative.own_rank": p.diff(28).rank(axis=1, pct=True) - 0.5,
            "relative.breadth": r * 0
            + np.sign(p.diff(28)).mean(axis=1).to_numpy()[:, None],
            "relative.dispersion": r * 0 + r.std(axis=1).to_numpy()[:, None],
            "relative.carry": -d["rate"].rolling(7).mean(),
            "relative.crowding": -d["rate"].rolling(7).mean() * np.sign(p.diff(28)),
            "relative.lag_beta": r.rolling(28)
            .cov(ret_btc.shift())
            .div(ret_btc.rolling(28).var(), axis=0),
        }
    )
    features["flow.session_reversal"] = features["flow.first"] - features["flow.last"]
    features["risk.efficient_trend"] = features["price.path_28"] * (
        1 / (1 + rv / median(rv))
    )
    features["relative.crowded_flow"] = flow * features["relative.own_rank"]
    features["relative.trend_regime"] = (
        features["price.ret_28"] * features["relative.breadth"]
    )
    features = {
        k: x.where(valid).replace([np.inf, -np.inf], np.nan).shift(2)
        for k, x in features.items()
    }
    matrix = pd.DataFrame({k: x.stack(future_stack=True) for k, x in features.items()})
    return matrix, features, risk.shift(2)


def fit(
    d,
    features,
    risk,
    *,
    include_rates=False,
    price_only=False,
    fit_start=TRAIN_START,
    fit_end=TRAIN_END,
    regularization=1.0,
    tree_leaves=7,
):
    arr = d["arrival"]
    horizon = 7 if price_only else 1
    funding = (d["cash"] - d["before"] + d["before"].shift(-1)).div(arr)
    y = (
        (
            (
                np.log(arr.shift(-horizon) / arr)
                - funding.rolling(horizon).sum().shift(1 - horizon)
            )
            / risk
            / np.sqrt(horizon)
        )
        .clip(-8, 8)
        .stack(future_stack=True)
    )
    x = (
        features.filter(like="price.")
        if price_only
        else features
        if include_rates
        else features.drop(columns=list(FUNDING_FEATURES))
    )
    days = x.index.get_level_values(0)
    train = (
        (days >= fit_start)
        & (days + horizon * DAY < fit_end)
        & y.notna()
        & x.notna().any(axis=1)
    )
    bundle = {}
    for name, learner in (
        ("ridge", Ridge(alpha=100 * regularization)),
        ("logit", LogisticRegression(C=0.1 / regularization, max_iter=250)),
        ("huber", HuberRegressor(alpha=regularization, epsilon=1.35, max_iter=400)),
        (
            "tree",
            HistGradientBoostingRegressor(
                max_iter=75,
                max_leaf_nodes=tree_leaves,
                min_samples_leaf=80,
                l2_regularization=10 * regularization,
                early_stopping=False,
                random_state=41,
            ),
        ),
    ):
        pipe = make_pipeline(
            SimpleImputer(strategy="median", add_indicator=True),
            StandardScaler(),
            learner,
        )
        label = y.loc[train]
        with threadpool_limits(limits=1):
            pipe.fit(
                x.loc[train], (label > 0).astype(int) if name == "logit" else label
            )
        bundle[name] = pipe
        if price_only:
            break
    return bundle, list(x.columns)


def predict(fits, cols, features):
    x = features[cols]
    test = (x.index.get_level_values(0) >= TRAIN_END) & x.notna().any(axis=1)
    votes = {}
    for name, model in fits.items():
        with threadpool_limits(limits=1):
            result = (
                model.decision_function(x.loc[test])
                if name == "logit"
                else model.predict(x.loc[test])
            )
        votes[name] = pd.Series(result, index=x.index[test]).unstack()
    return votes


def combine(votes, halflife=7):
    if len(votes) == 1:
        return next(iter(votes.values()))
    s = sum(np.sign(v) for v in votes.values()) / len(votes)
    return (
        s.ewm(halflife=halflife, adjust=False, ignore_na=True).mean().where(s.notna())
    )
