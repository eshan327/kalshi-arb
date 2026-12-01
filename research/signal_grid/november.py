"""Final direct Kalshi test of the frozen BTC-relative reversal on unseen November orders."""

import json
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd
from hedged_funding import PRODUCTS, iso
from hedged_funding import get as spot_get
from panel_data import epoch, store_frame
from perps_portability import BASE
from quarterly_carry import archive

from data.kalshi_perps import get_perps

from .data import PERPS, ROOT, stamp
from .liquidation import reconcile, source
from .perps import DAY, detail, replay, transfer_feed, weights


def references():
    out = ROOT / "november"
    out.mkdir(parents=True, exist_ok=True)

    def one(c):
        sym = c + "USDT"
        day0 = stamp("2026-09-25")
        end = stamp("2026-11-27")
        old = pd.read_parquet(ROOT / "perps" / c / "2026-10.parquet").set_index("day").close
        recent = []
        for d in pd.date_range("2026-11-01", "2026-11-25"):
            day = str(d.date())
            url = f"{BASE}/futures/um/daily/klines/{sym}/1d/{sym}-1d-{day}.zip"
            f = archive(ROOT / "reference", url, [0, 4], ["ts", "close"])
            if len(f) != 1:
                raise ValueError(url)
            recent.append(f.set_index("ts").close)
        original = pd.concat([old, *recent])
        original.index = original.index.astype(int)
        r = spot_get(
            f"{PRODUCTS}/{c}-USD/candles",
            params={"start": iso(day0), "end": iso(end), "granularity": 86400},
        )
        r.raise_for_status()
        cb = (
            pd.DataFrame(r.json(), columns=["day", "low", "high", "open", "close", "vol"])
            .set_index("day")
            .close
        )
        both = (
            pd.concat([original.rename("binance"), cb.rename("coinbase")], axis=1)
            .sort_index()
            .rename_axis("day")
        )
        store_frame(both.reset_index(), out / (c + ".parquet"))
        raw = get_perps(
            "/funding_rates/historical",
            ticker="KX" + c + "PERP",
            start_ts=stamp("2026-11-25"),
            end_ts=stamp("2026-11-28"),
        )["funding_rates"]
        store_frame(
            pd.DataFrame(
                [
                    (epoch(r["funding_time"]), float(r["funding_rate"]), float(r["mark_price"]))
                    for r in raw
                ],
                columns=["ts", "rate", "mark"],
            ),
            out / (c + "-funding.parquet"),
        )

    with ThreadPoolExecutor(5) as pool:
        list(pool.map(one, PERPS))


def evaluate():
    frames = {
        c: pd.read_parquet(ROOT / "november" / (c + ".parquet")).set_index("day") for c in PERPS
    }
    dates = ("2026-11-01", "2026-11-26")
    idx = np.arange(stamp("2026-10-01"), stamp("2026-11-27"), DAY)
    market = []
    fund = []
    for c in PERPS:
        market.append(source(c, stamp("2026-11-27")))
        fund.append(
            pd.read_parquet(ROOT / "november" / (c + "-funding.parquet"))
            .set_index("ts")
            .sort_index()
        )
    result = {}
    for name in ("binance", "coinbase"):
        p = pd.DataFrame({c: v[name] for c, v in frames.items()}).reindex(idx)
        s = -np.log(p).diff(28)
        s = s.sub(s.BTC, axis=0).shift()
        f, qa = transfer_feed({"close": p}, dates)
        if s.loc[f["idx"]].isna().any().any():
            raise ValueError("Missing reference price")
        w = weights(s, "directional", 1).loc[f["idx"]].to_numpy()
        o = reconcile(replay(w, f), f, (market, fund))
        result[name] = {
            **detail(name, "november", o, f),
            **qa,
            "timed_residual": o["timed_residual"],
            "held_funding_gaps": int(((np.abs(o["q"]) > 1e-8) & f["gap"]).sum()),
            "late_funding_unverified": o["late_funding_unverified"],
        }
        pd.DataFrame(o["late_fills"]).to_csv(ROOT / f"perps-november-{name}-late.csv", index=False)
    (ROOT / "november-results.json").write_text(json.dumps(result, indent=2) + "\n")
