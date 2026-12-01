"""As-of features and separately named execution/settlement fields for fixed horizons."""

import argparse
import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd
from panel_data import LAST, stamp, store_frame
from scipy.special import ndtr

HORIZONS = (3, 5, 8, 10)
PRIMARY = ("DOGE", "HYPE", "NEAR", "ZEC", "COPPER")
QUOTE_FEATURES = [
    "mid",
    "spread",
    "change1",
    "change3",
    "from_first",
    "q_range",
    "trade_gap",
    "log_volume3",
    "volume_accel",
    "oi_change",
    "h",
    "hour_sin",
    "hour_cos",
    "weekend",
    "metal",
]
FLOW_FEATURES = [
    "tape_last",
    "tape_vwap3",
    "tape_range",
    "log_qty3",
    "log_prints3",
    "imb1",
    "imb3",
    "imb_open",
    "tape_move3",
    "tape_activity",
    "tape_spread_proxy",
]
REF_FEATURES = [
    "u1",
    "u3",
    "u15",
    "u60",
    "vol5",
    "vol60",
    "ext_imb",
    "move_open",
    "digital",
    "basis_digital",
    "venue_basis",
    "perp_spread",
    "perp_activity",
    "funding",
    "btc3",
    "btc15",
    "peer_quote_move",
    "peer_flow",
    "peer_return",
]
TAPE_FEATURES = FLOW_FEATURES + [
    "u1",
    "u3",
    "u15",
    "u60",
    "vol5",
    "vol60",
    "ext_imb",
    "move_open",
    "digital",
    "btc3",
    "btc15",
    "h",
    "hour_sin",
    "hour_cos",
    "weekend",
    "metal",
]


def safe_ratio(a, b):
    return np.divide(a, b, out=np.full(np.shape(a), np.nan, dtype=float), where=np.asarray(b) != 0)


def matrix(frame, terms, fields):
    arr = {f: np.full((len(terms), 16), np.nan) for f in fields}
    pos = terms.index.get_indexer(frame.ticker)
    f = frame.loc[pos >= 0]
    pos = pos[pos >= 0]
    delta = f.end_period_ts.to_numpy() - terms.open_ts.to_numpy()[pos]
    n = (delta // 60).astype(int)
    keep = (delta % 60 == 0) & (n > 0) & (n <= 15)
    if f.loc[keep].duplicated(["ticker", "end_period_ts"]).any():
        raise ValueError("Duplicate market-minute")
    for name, values in arr.items():
        values[pos[keep], n[keep]] = f[name].to_numpy(dtype=float)[keep]
    return arr


def read_reference(root, coin):
    d = root / "underlying" / coin
    ext = (
        pd.read_parquet(d).set_index("end_period_ts").sort_index() if d.is_dir() else pd.DataFrame()
    )
    pp = root / "perps" / (coin + ".parquet")
    p = (
        pd.read_parquet(pp).set_index("end_period_ts").sort_index()
        if pp.exists()
        else pd.DataFrame()
    )
    times = ext.index.union(p.index)
    if len(times) == 0:
        return pd.DataFrame()
    out = pd.DataFrame(index=np.arange(min(times), max(times) + 1, 60))
    ext_close = ext.close.reindex(out.index) if len(ext) else pd.Series(np.nan, index=out.index)
    pmid = pd.Series(np.nan, index=out.index)
    if len(p):
        p = p.reindex(out.index)
        pmid = ((p.ask + p.bid) / 2).where((p.bid > 0) & (p.ask >= p.bid))
        out["perp_spread"] = 10000 * (p.ask - p.bid) / pmid
        out["perp_activity"] = np.log1p(p.volume)
    # Each asset uses a fixed venue across time. Earlier missing klines stay missing.
    out["price"] = ext_close if len(ext) else pmid
    out["venue_basis"] = 10000 * np.log(pmid / ext_close)
    if len(ext):
        out["ext_imb"] = (
            2 * ext.taker_notional / ext.notional.where(ext.notional > 0) - 1
        ).reindex(out.index)
    logp = np.log(out.price.where(out.price > 0))
    ret = logp.diff()
    for k in (1, 3, 15, 60):
        out[f"u{k}"] = 10000 * logp.diff(k)
    for k in (5, 60):
        out[f"vol{k}"] = 10000 * ret.rolling(k, min_periods=k).std(ddof=0)
    fr = root / "funding" / (coin + ".parquet")
    if fr.exists():
        fund = pd.read_parquet(fr).drop_duplicates("ts").sort_values("ts")
        if len(fund):
            # Funding events can be published late; embargo a full hour.
            fund = fund.set_index(fund.ts + 3600).rate
            out["funding"] = 10000 * fund.reindex(out.index, method="ffill", tolerance=86400)
    return out


def aggregate_anchors(terms, ref):
    if ref.empty:
        return pd.DataFrame()
    marks = pd.DataFrame(
        {
            "published": terms.settled_ts,
            "closed": terms.close_ts,
            "basis": np.log(
                ref.price.reindex(terms.close_ts).to_numpy()
                / terms.expiration_value.where(terms.expiration_value > 0)
            ),
        }
    )
    marks = marks.dropna().sort_values("published")
    marks["center"] = marks.basis.rolling(4).median()
    marks["dev"] = marks.basis.rolling(4).std(ddof=0)
    marks["oldest"] = marks.closed.rolling(4).min()
    return marks.reset_index(drop=True)


def build_asset(root, coin, terms, con, btc):
    terms = (
        terms[
            (terms.close_ts - terms.open_ts == 900)
            & (terms.open_ts < stamp(LAST) + 86400)
            & (terms.settled_ts >= terms.close_ts)
            & terms.result.isin(["yes", "no"])
        ]
        .set_index("ticker")
        .sort_index()
    )
    if terms.empty:
        return None, {}
    paths = [str(root / "mirror/quote_history/*.parquet"), str(root / "official/*.parquet")]
    quotes = con.execute(
        """
      select * exclude(priority) from (
        select a.*,0 priority from read_parquet(?,union_by_name=true) a where coin=?
        union all by name
        select b.*,1 priority from read_parquet(?,union_by_name=true) b where coin=?
      ) qualify row_number() over(partition by ticker,end_period_ts order by priority desc)=1
    """,
        [paths[0], coin, paths[1], coin],
    ).df()
    matched = quotes[quotes.ticker.isin(terms.index)]
    m = terms.reindex(matched.ticker)
    wrong = (
        (matched.result.notna().to_numpy() & (m.result.to_numpy() != matched.result.to_numpy()))
        | (m.open_ts.to_numpy() != matched.open_ts.to_numpy())
        | (m.close_ts.to_numpy() != matched.close_ts.to_numpy())
    )
    if wrong.any():
        raise ValueError(
            f"Official contract mismatch on {coin}: {matched.loc[wrong, 'ticker'].iloc[0]}"
        )
    tape = con.execute(
        "select * from read_parquet(?) where starts_with(ticker,?)",
        [str(root / "flow/*.parquet"), "KX" + coin + "15M-"],
    ).df()
    q = matrix(quotes, terms, ["yes_bid", "yes_ask", "last", "volume", "open_interest"])
    f = matrix(
        tape,
        terms,
        [
            "trade_last",
            "trade_vwap",
            "trade_low",
            "trade_high",
            "prints",
            "quantity",
            "yes_qty",
            "no_qty",
        ],
    )
    mid = (q["yes_ask"] + q["yes_bid"]) / 2
    valid = (q["yes_bid"] >= 0) & (q["yes_bid"] < q["yes_ask"]) & (q["yes_ask"] <= 1)
    mid[~(valid & (q["yes_bid"] > 0) & (q["yes_ask"] < 1))] = np.nan
    ref = read_reference(root, coin)
    anchors = aggregate_anchors(terms, ref)
    opened = terms.open_ts.to_numpy()
    frames = []
    for h in HORIZONS:
        i = 15 - h
        ts = opened + 60 * i
        fr = pd.DataFrame(
            {
                "ticker": terms.index,
                "coin": coin,
                "ts": ts,
                "h": h,
                "settled": terms.settled_ts.to_numpy(),
                "y": (terms.result == "yes").astype(int).to_numpy(),
                "decision_bid": q["yes_bid"][:, i],
                "decision_ask": q["yes_ask"][:, i],
            }
        )
        fr["mid"] = mid[:, i]
        fr["spread"] = q["yes_ask"][:, i] - q["yes_bid"][:, i]
        fr["change1"] = mid[:, i] - mid[:, i - 1]
        fr["change3"] = mid[:, i] - mid[:, i - 3]
        fr["from_first"] = mid[:, i] - mid[:, 1]
        fr["q_range"] = np.nanmax(mid[:, 1 : i + 1], axis=1) - np.nanmin(mid[:, 1 : i + 1], axis=1)
        fr["trade_gap"] = q["last"][:, i] - fr.mid
        qty = np.sum(q["volume"][:, i - 2 : i + 1], axis=1)
        fr["log_volume3"] = np.log1p(qty)
        fr["volume_accel"] = np.log1p(q["volume"][:, i]) - np.log1p(qty / 3)
        fr["oi_change"] = np.log1p(q["open_interest"][:, i]) - np.log1p(
            q["open_interest"][:, i - 3]
        )
        for lag in (1, 2, 3, 4):
            n = i + lag
            for key, col in (("bid", "yes_bid"), ("ask", "yes_ask")):
                fr[f"exec_{key}{lag}"] = (
                    np.where(valid[:, n], q[col][:, n], np.nan) if n < 15 else np.nan
                )
        part = slice(i - 2, i + 1)
        available = np.isfinite(f["prints"][:, part]).any(axis=1)

        def summed(name, sl):
            a = f[name][:, sl]
            return np.where(np.isfinite(a).any(axis=1), np.nansum(a, axis=1), np.nan)

        amount = summed("quantity", part)
        plus = summed("yes_qty", part)
        minus = summed("no_qty", part)
        fr["tape_last"] = f["trade_last"][:, i]
        fr["tape_vwap3"] = safe_ratio(
            np.nansum(f["quantity"][:, part] * f["trade_vwap"][:, part], axis=1), amount
        )
        fr["tape_range"] = np.nanmax(f["trade_high"][:, part], axis=1) - np.nanmin(
            f["trade_low"][:, part], axis=1
        )
        fr["log_qty3"] = np.log1p(amount)
        fr["log_prints3"] = np.log1p(summed("prints", part))
        fr["imb1"] = safe_ratio(f["yes_qty"][:, i] - f["no_qty"][:, i], f["quantity"][:, i])
        fr["imb3"] = safe_ratio(plus - minus, amount)
        whole = slice(1, i + 1)
        fr["imb_open"] = safe_ratio(
            summed("yes_qty", whole) - summed("no_qty", whole), summed("quantity", whole)
        )
        fr["tape_move3"] = f["trade_last"][:, i] - f["trade_last"][:, i - 3]
        fr["tape_activity"] = np.log1p(f["quantity"][:, i]) - np.log1p(amount / 3)
        fr["tape_spread_proxy"] = f["trade_high"][:, i] - f["trade_low"][:, i]
        fr["hour_sin"] = np.sin(2 * np.pi * (ts % 86400) / 86400)
        fr["hour_cos"] = np.cos(2 * np.pi * (ts % 86400) / 86400)
        fr["weekend"] = ((ts // 86400 + 3) % 7 >= 5).astype(int)
        fr["metal"] = int(
            coin in ("GOLD", "SILVER", "COPPER", "PLATINUM", "PALLADIUM", "WTI", "NATGAS")
        )
        for name in [
            "u1",
            "u3",
            "u15",
            "u60",
            "vol5",
            "vol60",
            "ext_imb",
            "venue_basis",
            "perp_spread",
            "perp_activity",
            "funding",
        ]:
            fr[name] = ref[name].reindex(ts).to_numpy() if name in ref else np.nan
        if not ref.empty:
            price = ref.price.reindex(ts).to_numpy()
            fr["move_open"] = 10000 * np.log(price / ref.price.reindex(opened).to_numpy())
            sd = fr.vol60.where(fr.vol60 > 0).to_numpy() / 10000
            fr["digital"] = ndtr(fr.move_open.to_numpy() / 10000 / (sd * np.sqrt(h)))
            if len(anchors):
                rhs = pd.merge_asof(
                    pd.DataFrame({"t": ts.astype(float), "idx": np.arange(len(ts))}).sort_values(
                        "t"
                    ),
                    anchors,
                    left_on="t",
                    right_on="published",
                    allow_exact_matches=False,
                ).sort_values("idx")
                distance = (
                    np.log(price / terms.floor_strike.where(terms.floor_strike > 0).to_numpy())
                    - rhs.center.to_numpy()
                )
                fr["basis_digital"] = np.where(
                    ts - rhs.oldest.to_numpy() <= 5400,
                    ndtr(distance / np.sqrt(sd**2 * h + rhs.dev.to_numpy() ** 2)),
                    np.nan,
                )
        for name in ("digital", "basis_digital", "move_open"):
            if name not in fr:
                fr[name] = np.nan
        fr["btc3"] = btc.u3.reindex(ts).to_numpy()
        fr["btc15"] = btc.u15.reindex(ts).to_numpy()
        frames.append(fr[fr.mid.notna() | available])
    return pd.concat(frames), {
        "official_terms": len(terms),
        "quote_bars": len(quotes),
        "matched_bars": len(matched),
        "missing_official_terms": len(quotes) - len(matched),
        "flow_minutes": len(tape),
        "prints": int(tape.prints.sum()),
    }


def build(root):
    import warnings

    btc = read_reference(root, "BTC")
    frames = []
    counts = {}
    with duckdb.connect(config={"threads": 3}) as con, warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="All-NaN slice encountered")
        for path in sorted((root / "terms").glob("*.parquet")):
            frame, stats = build_asset(root, path.stem, pd.read_parquet(path), con, btc)
            if frame is None:
                continue
            counts[path.stem] = stats
            frames.append(frame)
            print(path.stem, stats, flush=True)
    panel = pd.concat(frames, ignore_index=True).sort_values(["ts", "coin"])
    for feature, name in [
        ("change1", "peer_quote_move"),
        ("imb3", "peer_flow"),
        ("u3", "peer_return"),
    ]:
        groups = panel.groupby(["ts", "metal"])[feature]
        panel[name] = (groups.transform("sum") - panel[feature].fillna(0)) / (
            groups.transform("count") - panel[feature].notna()
        ).replace(0, np.nan)
    if panel.duplicated(["ticker", "h"]).any():
        raise ValueError("Duplicate decision")
    panel = panel.replace([np.inf, -np.inf], np.nan)
    for col in panel.select_dtypes("float64"):
        if col != "settled":
            panel[col] = panel[col].astype("float32")
    store_frame(panel, root / "features.parquet")
    (root / "coverage.json").write_text(json.dumps(counts, indent=2) + "\n")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    build(p.parse_args().root)
