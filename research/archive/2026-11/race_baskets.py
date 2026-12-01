"""Replay complete and partial Coin Race baskets, accounting for fractional payouts."""

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd
from coin_race import COINS
from panel_search import fees
from range_replication import TradeTape


def proposals(bids, asks):
    """Return the best guaranteed margin and selected legs per synchronized book."""
    valid = np.isfinite(bids + asks).all(axis=1) & ((bids >= 0) & (asks <= 1) & (bids < asks)).all(
        axis=1
    )
    yes = 0.99 - (asks + fees(asks) + 0.01).sum(axis=1)
    yes[~((asks > 0) & (asks < 1)).all(axis=1)] = -np.inf
    # Each added NO contributes its bid less its own costs, with a common $1.01 liability.
    benefit = bids - fees(1 - bids) - 0.01
    benefit[(bids <= 0) | (bids >= 1)] = -np.inf
    rank = np.argsort(-benefit, axis=1, kind="stable")
    ranked = np.take_along_axis(benefit, rank, axis=1)
    size = np.maximum(2, (ranked > 0).sum(axis=1))
    take = np.arange(len(COINS))[None, :] < size[:, None]
    no = np.where(take, ranked, 0.0).sum(axis=1) - 1.01
    choose_yes = yes >= no
    legs = np.zeros(bids.shape, dtype=bool)
    np.put_along_axis(legs, rank, take, axis=1)
    legs[choose_yes] = True
    return np.where(valid, np.maximum(yes, no), -np.inf), choose_yes, legs, valid


def run(root, source):
    tape = TradeTape(root)
    ledger = []
    summary = []
    for start, end in (("2026-10-01", "2026-11-08"), ("2026-11-09", "2026-11-26")):
        counts = {"events": 0, "events_with_books": 0, "decision_books": 0, "signals": 0}
        maxima = []
        for date in pd.date_range(start, end):
            raw = pd.read_parquet(source / "bars" / f"{date.date()}.parquet")
            counts["events"] += raw.event.nunique()
            if raw.empty:
                continue
            hourly = raw.pivot(
                index=["event", "ts"], columns="coin", values=["bid", "ask"]
            ).sort_index()
            meta = raw.drop_duplicates(["event", "coin"]).set_index(["event", "coin"])
            by_event = meta.reset_index().drop_duplicates("event").set_index("event").close
            ttl = by_event.reindex(
                hourly.index.get_level_values(0)
            ).to_numpy() - hourly.index.get_level_values(1)
            decision = hourly[(ttl >= 120) & (ttl <= 780)]
            b = decision["bid"].reindex(columns=COINS).to_numpy()
            a = decision["ask"].reindex(columns=COINS).to_numpy()
            margins, yes, legs, valid = proposals(b, a)
            counts["decision_books"] += int(valid.sum())
            counts["events_with_books"] += decision.index.get_level_values(0)[valid].nunique()
            if np.isfinite(margins).any():
                maxima.append(float(margins[np.isfinite(margins)].max()))
            used = set()
            for i in np.flatnonzero(margins >= 0.01 - 1e-9):
                event, t = decision.index[i]
                if event in used:
                    continue
                used.add(event)
                counts["signals"] += 1
                side = "yes" if yes[i] else "no"
                for j in np.flatnonzero(legs[i]):
                    coin = COINS[j]
                    m = meta.loc[(event, coin)]
                    cap = a[i, j] if yes[i] else 1 - b[i, j]
                    price = tape.price(m.ticker, t + 60, side)
                    q = hourly.loc[(event, t + 60)] if (event, t + 60) in hourly.index else None
                    arrival = np.nan
                    if q is not None and 0 <= q["bid", coin] < q["ask", coin] <= 1:
                        arrival = q["ask", coin] if yes[i] else 1 - q["bid", coin]
                    px = max(price, arrival) if np.isfinite([price, arrival]).all() else np.nan
                    filled = bool(0 < px <= cap + 1e-8)
                    y = m.payout if yes[i] else 1 - m.payout
                    net = y - px - float(fees(px)) if filled else 0.0
                    ledger.append(
                        {
                            "window": start,
                            "event": event,
                            "clock": t,
                            "ticker": m.ticker,
                            "side": side,
                            "cap": cap,
                            "basket_floor_margin": margins[i],
                            "offer": arrival,
                            "trade": price,
                            "filled": filled,
                            "payout": y,
                            "net": net,
                            "stress": net - 0.01 * filled,
                        }
                    )
        f = pd.DataFrame([r for r in ledger if r["window"] == start])
        g = f.groupby("event").filled if len(f) else None
        summary.append(
            dict(
                start=start,
                end=end,
                **counts,
                best_indicated_stressed_margin=max(maxima) if maxima else None,
                submitted_legs=len(f),
                filled_legs=int(f.filled.sum()) if len(f) else 0,
                complete=int(g.all().sum()) if g is not None else 0,
                partial=int((g.any() & ~g.all()).sum()) if g is not None else 0,
                net=float(f.net.sum()) if len(f) else 0,
                stress=float(f.stress.sum()) if len(f) else 0,
            )
        )
    pd.DataFrame(
        ledger,
        columns=[
            "window",
            "event",
            "clock",
            "ticker",
            "side",
            "cap",
            "basket_floor_margin",
            "offer",
            "trade",
            "filled",
            "payout",
            "net",
            "stress",
        ],
    ).to_csv(root / "race-baskets-orders.csv", index=False)
    (root / "race-baskets.json").write_text(json.dumps(summary, indent=2) + "\n")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, default=Path("output/cross-market"))
    p.add_argument("--source", type=Path, default=Path("output/coin-race"))
    args = p.parse_args()
    run(args.out, args.source)
