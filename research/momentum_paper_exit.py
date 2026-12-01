"""Close one prospectively observed weekly basket using displayed size and posted funding."""

import argparse
import json
import time
from pathlib import Path

from momentum_depth import sweep
from panel_data import epoch

from data.kalshi_perps import get_perps


def wait_until(ts):
    while time.time() < ts:
        time.sleep(min(60, max(0.01, ts - time.time())))


def cash(q, entry, close, mark_rates):
    lots = abs(q)
    notional = lots * (entry + close)
    funding = -q * sum(mark_rates)
    net = q * (close - entry) + funding - 0.0012 * notional
    return {
        "funding": funding,
        "fees": 0.0012 * notional,
        "net": net,
        "stressed": net - 0.0005 * notional,
    }


def settle(source, out, carry):
    header = json.loads(source.read_text().splitlines()[0])
    if header["event"] != "registered" or not header["scheduled"]:
        raise ValueError("Require a scheduled forward receipt")
    opening = header["decision"] + 3600 + 120
    target = opening + 7 * 86400
    universe = json.loads((carry / "universe.json").read_text())
    with out.open("x", buffering=1) as fd:

        def save(event, **kw):
            fd.write(json.dumps({"event": event, "received": time.time(), **kw}) + "\n")

        save("registered", entry_receipt=source.name, planned_exit=target)
        wait_until(opening + 180)
        events = [json.loads(s) for s in source.read_text().splitlines()]
        entries = {
            r["coin"]: r
            for r in events
            if r["event"] == "gated_book" and r["fill"]["lots"]
        }
        if not any(r["event"] == "complete" for r in events):
            save("incomplete_entry_observation", recorded_positions=list(entries))
        if not entries:
            save(
                "complete"
                if any(r["event"] == "complete" for r in events)
                else "missing_entry_data",
                positions=0,
            )
            return
        left = {c: int(r["fill"]["lots"]) for c, r in entries.items()}
        save("hold", lots=left)
        wait_until(target)
        total = stress = 0.0
        for attempt in range(6):
            for c, n in left.copy().items():
                if not n:
                    continue
                entry = entries[c]
                long = entry["lots"] > 0
                ticker = universe[c]["ticker"]
                try:
                    book = get_perps(f"/markets/{ticker}/orderbook", depth=100)[
                        "orderbook"
                    ]
                    ts = time.time()
                    levels = sorted(
                        (
                            (float(p), float(q))
                            for p, q in book["bids" if long else "asks"]
                        ),
                        reverse=long,
                    )
                    fill = sweep(levels, n)
                    if not fill["lots"]:
                        save("no_depth", coin=c, observed=ts)
                        continue
                    rates = get_perps(
                        "/funding_rates/historical",
                        ticker=ticker,
                        start_ts=int(entry["received"]),
                        end_ts=int(ts),
                    )["funding_rates"]
                except (OSError, RuntimeError, ValueError, KeyError) as exc:
                    save("unavailable", coin=c, error=type(exc).__name__)
                    continue
                flows = {
                    epoch(r["funding_time"]): float(r["mark_price"])
                    * float(r["funding_rate"])
                    for r in rates
                    if r["market_ticker"] == ticker
                    and entry["received"] < epoch(r["funding_time"]) <= ts
                }
                if not flows:
                    save("missing_funding", coin=c, observed=ts)
                    continue
                result = cash(
                    fill["lots"] if long else -fill["lots"],
                    entry["fill"]["vwap"],
                    fill["vwap"],
                    flows.values(),
                )
                left[c] -= fill["lots"]
                total += result["net"]
                stress += result["stressed"]
                save(
                    "exit",
                    coin=c,
                    observed=ts,
                    fill=fill,
                    remaining=left[c],
                    funding_events=len(flows),
                    **result,
                )
            if not any(left.values()):
                break
            if attempt < 5:
                time.sleep(60)
        save(
            "complete" if not any(left.values()) else "partial",
            remaining=left,
            closed_net=total,
            closed_stressed=stress,
        )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("entry", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--carry", type=Path, default=Path("output/hedged-funding"))
    a = p.parse_args()
    settle(a.entry, a.out, a.carry)
