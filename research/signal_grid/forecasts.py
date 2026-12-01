"""Pooled Perps forecasts with fixed pre-2024 training and portable features."""

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.impute import SimpleImputer
from sklearn.linear_model import Ridge
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from threadpoolctl import threadpool_limits

from .data import stamp


def features(panel, btc):
    ok = panel["minutes"].eq(1440)
    price = np.log(panel["close"].where(ok))
    vals = {}
    for n in (1, 7, 28):
        change = price.diff(n)
        vals[f"trend{n}"] = change
        vals[f"relative{n}"] = change.sub(np.log(btc).diff(n), axis=0)
        vals[f"carry{n}"] = panel["rate"].rolling(n).sum()
        vals[f"flow{n}"] = (2 * panel["buy"] / panel["notional"] - 1).rolling(n).mean()
    vals["range"] = (panel["close"] - panel["low"]) / (panel["high"] - panel["low"]).replace(
        0, np.nan
    )
    vals["volume"] = np.log(panel["notional"] / panel["notional"].rolling(28).median())
    vals["downside"] = panel["down"] / panel["rv"].replace(0, np.nan)
    for t in ("close6", "close12", "close18"):
        vals[t] = np.log(panel[t] / panel["open"])
    return pd.DataFrame(
        {key: v.where(ok).shift().stack(future_stack=True) for key, v in vals.items()}
    ).replace([np.inf, -np.inf], np.nan)


def forecasts(panel, predict=None, reference=None):
    btc = panel["close"].BTC.where(panel["minutes"].BTC.eq(1440))
    frame = features(panel, btc)
    test = (
        features(predict, btc if reference is None else reference) if predict is not None else frame
    )
    assets = (predict if predict is not None else panel)["close"].columns
    day = frame.index.get_level_values(0)
    p = np.log(panel["arrival"])
    out = {}
    with threadpool_limits(limits=1):
        for horizon in (1, 7, 28):
            raw = p.shift(-horizon) - p
            for target, ys in (("total", raw), ("relative", raw.sub(raw.BTC, axis=0))):
                y = ys.stack(future_stack=True).reindex(frame.index)
                mask = (
                    (day >= stamp("2022-01-01"))
                    & (day + horizon * 86400 < stamp("2024-01-01"))
                    & y.notna()
                    & frame.notna().any(axis=1)
                )
                for name, learner in (
                    (
                        "ridge",
                        make_pipeline(
                            SimpleImputer(strategy="median", add_indicator=True),
                            StandardScaler(),
                            Ridge(alpha=100),
                        ),
                    ),
                    (
                        "boost",
                        HistGradientBoostingRegressor(
                            max_iter=60,
                            max_leaf_nodes=7,
                            min_samples_leaf=80,
                            l2_regularization=10,
                            random_state=2711,
                            early_stopping=False,
                        ),
                    ),
                ):
                    learner.fit(frame.loc[mask], y.loc[mask])
                    score = (
                        pd.Series(learner.predict(test), index=test.index)
                        .where(test.notna().any(axis=1))
                        .unstack()
                        .reindex(columns=assets)
                    )
                    for bp in (0, 17, 34):
                        out[f"{name}_{target}_{horizon}d_{bp}bp"] = score.where(
                            score.abs() >= bp / 10000
                        )
    return out
