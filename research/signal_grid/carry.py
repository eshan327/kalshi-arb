"""Hold opposite positions on the two perpetual venues when published carry covers costs."""

import json
from fractions import Fraction
from math import floor, lcm
from pathlib import Path

import numpy as np
import pandas as pd
from hedged_funding import PRODUCTS, iso
from hedged_funding import get as spot_get

from .data import PERPS, ROOT, stamp
from .liquidation import bn_day, source
from .perps import DAY, LOTS

WINDOWS = {
    "develop": ("2026-07-01", "2026-08-31"),
    "validate": ("2026-09-01", "2026-09-30"),
    "test": ("2026-10-01", "2026-10-31"),
}


def common_unit(a, b):
    x, y = Fraction(str(a)), Fraction(str(b))
    den = lcm(x.denominator, y.denominator)
    return lcm(int(x * den), int(y * den)) / den


def inputs():
    k = pd.concat([pd.read_parquet(p) for p in sorted((ROOT / "kalshi").glob("*.parquet"))])
    meta = json.loads(Path("output/hedged-funding/universe.json").read_text())
    fxfile = ROOT / "fx-usdt.parquet"
    if not fxfile.exists():
        r = spot_get(
            f"{PRODUCTS}/USDT-USD/candles",
            params={
                "start": iso(stamp("2026-06-01")),
                "end": iso(stamp("2026-11-01")),
                "granularity": 86400,
            },
        )
        r.raise_for_status()
        pd.DataFrame(r.json(), columns=["day", "low", "high", "open", "close", "vol"]).to_parquet(
            fxfile, index=False
        )
    fx = pd.read_parquet(fxfile).set_index("day").close
    data = {}
    for c, blot in zip(PERPS, LOTS, strict=True):
        exchange = k[k.coin == c].set_index("ts").sort_index()
        f = Path("output/hedged-funding/funding") / (c + ".parquet")
        early = Path("output/perps-momentum/launch/carry/funding") / (c + ".parquet")
        frames = [pd.read_parquet(p) for p in (early, f) if p.exists()]
        kf = (
            pd.concat([g for g in frames if len(g)])
            .astype({"ts": "int64", "rate": "float64", "mark": "float64"})
            .drop_duplicates("ts")
            .set_index("ts")
            .sort_index()
        )
        bf = pd.read_parquet(ROOT / "funding" / c).set_index("ts").sort_index()
        b = pd.concat(
            [pd.read_parquet(p) for p in sorted((ROOT / "hedge" / c).glob("*.parquet"))]
        ).set_index("ts")
        data[c] = (exchange, b, kf, bf, float(meta[c]["size"]), blot, fx)
    return data


def covered(f, left, right):
    stream = f.loc[left + 1 : right]
    return stream, len(stream) > 0 and np.diff(np.r_[left, stream.index, right]).max() <= 43200


def asset(c, data, period, look, hold, hurdle):
    k, b, kf, bf, size, blot, fx = data
    unit = common_unit(size, blot)
    start, end = WINDOWS[period]
    clocks = [int(d.timestamp()) + 60 for d in pd.date_range(start, end, tz="UTC")]
    q = hedge = 0.0
    due = 0
    last = None
    previous_k = None
    previous_b = None
    out = []
    for idx, t in enumerate(clocks):
        h = t + 60
        bar = b.loc[h]
        rate = float(fx.loc[t // DAY * DAY - DAY])
        km = k.loc[t] if t in k.index else None
        mk = km.mid / size if km is not None else previous_k
        mb = bar.open
        gross = funding = fees = slippage = capital = 0.0
        gap = False
        if last is not None:
            if q:
                posted, ok = covered(kf, last, t)
                gap |= not ok
                funding -= q / size * float((posted.rate * posted.mark).sum())
                gross += q * (mk - previous_k)
            if hedge:
                posted, ok = covered(bf, last + 60, h)
                gap |= not ok
                funding -= hedge * float((posted.rate * posted.mark).sum()) * rate
                gross += hedge * (mb - previous_b) * rate
            capital = (
                0.04
                * (abs(q * (previous_k or 0)) + abs(hedge * previous_b * rate))
                / 2
                * (t - last)
                / (365 * DAY)
            )
        target = q
        indicated = False
        if idx == len(clocks) - 1 or (q and t >= due):
            target = 0.0
        elif abs(q) < 1e-8 and abs(hedge) < 1e-8 and km is not None:
            left = t - 3600 - look * DAY
            right = t - 3600
            a, ok1 = covered(kf, left, right)
            v, ok2 = covered(bf, left, right)
            if ok1 and ok2:
                edge = (v.rate.sum() - a.rate.sum()) * hold / look
                if abs(edge) > hurdle * 4 * 0.0017 + 0.04 * hold / 365:
                    indicated = True
                    target = np.sign(edge) * unit * floor(125 / (mk * unit))
        kchg = 0.0
        kpx = 0.0
        if km is not None and abs(target - q) > 1e-8:
            delta = target - q
            buy = delta > 0
            lots = km.ask_lots if buy else km.bid_lots
            kpx = (km.ask if buy else km.bid) / size
            if np.isfinite(kpx) and kpx > 0:
                kchg = np.sign(delta) * unit * floor(min(abs(delta), lots * size) / unit + 1e-8)
                if kchg:
                    if not q:
                        due = t + hold * DAY
                    q += kchg
                    gross -= kchg * (kpx - mk)
                    fees += abs(kchg) * kpx * 0.0012
                    slippage += abs(kchg) * kpx * 0.0005
        if abs(q) < 1e-8:
            q = 0.0
        delta = -q - hedge
        bpx = bar.high if delta > 0 else bar.low
        avail = bar.buy if delta > 0 else bar.volume - bar.buy
        bchg = np.sign(delta) * blot * floor(min(abs(delta), avail) / blot + 1e-8)
        hedge += bchg
        if abs(hedge) < 1e-8:
            hedge = 0.0
        gross -= bchg * (bpx - mb) * rate
        fees += abs(bchg) * bpx * rate * 0.0012
        slippage += abs(bchg) * bpx * rate * 0.0005
        out.append(
            {
                "coin": c,
                "ts": t,
                "signal": indicated,
                "k_change": kchg,
                "b_change": bchg,
                "k_qty": q,
                "b_qty": hedge,
                "hedge_mismatch": q + hedge,
                "k_price": kpx,
                "b_price": bpx,
                "fx": rate,
                "basis": gross,
                "funding": funding,
                "fees": fees,
                "capital": capital,
                "net": gross + funding - fees,
                "stress": gross + funding - fees - capital - slippage,
                "funding_gap": gap,
                "residual": abs(q * (mk or 0)) + abs(hedge * mb * rate)
                if idx == len(clocks) - 1
                else 0.0,
            }
        )
        previous_k = mk
        previous_b = mb
        last = t
    return pd.DataFrame(out)


def run(data, period, look, hold, hurdle):
    f = pd.concat([asset(c, v, period, look, hold, hurdle) for c, v in data.items()])
    active = f.k_change.abs() > 1e-8
    by = f.groupby("coin").stress.sum()
    return f, {
        "signals": int(f.signal.sum()),
        "trading_days": int(f.loc[active, "ts"].nunique()),
        "orders": int(active.sum()),
        "net": f.net.sum(),
        "stress": f.stress.sum(),
        "funding": f.funding.sum(),
        "fees": f.fees.sum(),
        "capital": f.capital.sum(),
        "basis": f.basis.sum(),
        "unmatched": int((f.hedge_mismatch.abs() > 1e-7).sum()),
        "residual": f.residual.sum(),
        "gaps": int(f.funding_gap.sum()),
        "ex_best": by.sum() - by.max(),
    }


def select():
    data = inputs()
    rows = []
    for look in (7, 28):
        for hold in (7, 28, 56):
            for hurdle in (1, 2):
                r = {"look": look, "hold": hold, "hurdle": hurdle}
                for period in ("develop", "validate"):
                    _, s = run(data, period, look, hold, hurdle)
                    r.update({period + "_" + k: v for k, v in s.items()})
                rows.append(r)
    f = pd.DataFrame(rows)
    f["eligible"] = (f.validate_orders > 0) & (f.validate_residual < 0.01) & (f.validate_gaps == 0)
    f = f.sort_values(
        ["eligible", "validate_stress", "look", "hold", "hurdle"],
        ascending=[False, False, True, True, True],
    )
    f.to_csv(ROOT / "carry-trials.csv", index=False)
    r = f.iloc[0]
    return {
        "look": int(r.look),
        "hold": int(r.hold),
        "hurdle": int(r.hurdle),
        "trials": len(f),
        "validation_stress": r.validate_stress,
        "active_trials": int(f.eligible.sum()),
    }


def close_late(data, ledger):
    records = []
    for c, row in ledger.groupby("coin").tail(1).set_index("coin").iterrows():
        if row.residual < 0.01:
            continue
        k, b, kf, bf, size, blot, fx = data[c]
        q = row.k_qty
        hedge = row.b_qty
        start = int(row.ts)
        mk = k.at[start, "mid"] / size
        mb = b.at[start + 60, "open"]
        tape = source(c, start + 60)
        side = "bid" if q < 0 else "ask"
        tr = tape[tape.side == side].copy()
        tr["minute"] = (tr.ts // 60).astype(int) * 60
        unit = common_unit(size, blot)
        market = {}
        for minute, g in tr.groupby("minute"):
            n = unit * floor(min(abs(q), g.lots.sum() * size) / unit + 1e-8)
            if n < unit * 0.5:
                continue
            kd = -np.sign(q) * n
            bd = -kd
            kt = int(g.ts.max())
            bt = int(minute) + 60
            day = str(pd.Timestamp(bt, unit="s", tz="UTC").date())
            if day not in market:
                market[day] = bn_day(c, day)
            qb = market[day].loc[bt]
            avail = qb.buy if bd > 0 else qb.volume - qb.buy
            kp = (g.px.max() if kd > 0 else g.px.min()) / size
            # A partially available hedge remains visible in the residual balance.
            bd = np.sign(bd) * blot * floor(min(abs(bd), avail) / blot + 1e-8)
            bp = qb.high if bd > 0 else qb.low
            rate = float(fx.loc[bt // DAY * DAY - DAY])
            kflow = kf.loc[start + 1 : kt]
            bflow = bf.loc[start + 61 : bt]
            cash = (
                kd / size * float((kflow.rate * kflow.mark).sum())
                + bd * float((bflow.rate * bflow.mark).sum()) * rate
            )
            basis = -kd * (kp - mk) - bd * (bp - mb) * rate
            notional = abs(kd) * kp + abs(bd) * bp * rate
            capital = (
                0.04
                * (abs(kd) * mk * (kt - start) + abs(bd) * mb * rate * (bt - start - 60))
                / (2 * 365 * DAY)
            )
            net = basis + cash - 0.0012 * notional
            q += kd
            hedge += bd
            records.append(
                {
                    "coin": c,
                    "k_ts": kt,
                    "b_ts": bt,
                    "k_change": kd,
                    "b_change": bd,
                    "k_price": kp,
                    "b_price": bp,
                    "basis": basis,
                    "funding": cash,
                    "fees": 0.0012 * notional,
                    "capital": capital,
                    "net": net,
                    "stress": net - 0.0005 * notional - capital,
                }
            )
            if abs(q) < unit * 0.5:
                break
        ledger.loc[(ledger.coin == c) & (ledger.ts == start), "residual"] = abs(q * mk) + abs(
            hedge * mb * row.fx
        )
    return pd.DataFrame(records)


def evaluate():
    cfg = json.loads(Path(__file__).with_name("selection.json").read_text())["carry"]
    data = inputs()
    f, s = run(data, "test", cfg["look"], cfg["hold"], cfg["hurdle"])
    s["timed_residual"] = s["residual"]
    late = close_late(data, f)
    if len(late):
        for key in ("basis", "funding", "fees", "capital", "net", "stress"):
            s[key] += late[key].sum()
    s["residual"] = f.residual.sum()
    by = f.groupby("coin").stress.sum()
    if len(late):
        by = by.add(late.groupby("coin").stress.sum(), fill_value=0)
    s["ex_best"] = by.sum() - by.max()
    f.to_csv(ROOT / "carry-transfer-legs.csv", index=False)
    late.to_csv(ROOT / "carry-late.csv", index=False)
    (ROOT / "carry-results.json").write_text(json.dumps(s, indent=2) + "\n")
