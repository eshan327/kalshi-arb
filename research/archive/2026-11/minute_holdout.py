"""Score the shared ETH, gold and silver lead-lag rule using completed bars."""

import argparse
import json
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

from holdout import execute, offer, stale_side, summarize, write_ledger

from research_signals import load_lines, quote


def score(history, perps):
    source = json.loads((history / "source.json").read_text())
    manifest = json.loads((perps / "manifest.json").read_text())
    asset = source["asset"]
    if (
        manifest["ticker"] != f"KX{asset}PERP"
        or source["environment"] != "prod"
        or manifest["environment"] != "prod"
        or manifest["start"] != source["start_close"]
        or manifest["end"] != source["end_close"]
    ):
        raise ValueError("Expected matching asset, venue and date windows")
    mids = {
        r["end_period_ts"]: sum(pair) / 2
        for r in load_lines(perps / "candles.jsonl")
        if (pair := quote(r, False))
    }
    quotes = defaultdict(dict)
    for row in load_lines(history / source["candles_file"]):
        bar = row["candle"]
        quotes[row["market_ticker"]][bar["end_period_ts"]] = quote(bar, True)
    rows, days, eligible = [], set(), set()
    start = int(datetime.fromisoformat(source["start_close"]).timestamp())
    for m in source["markets"]:
        opened, close = (
            int(datetime.fromisoformat(m[k]).timestamp()) for k in ("open_time", "close_time")
        )
        if close - opened != 900 or opened < start:
            continue
        ticker = m["ticker"]
        pairs = quotes[ticker]
        for t in range(opened + 120, close - 239, 60):
            pair, prior = pairs.get(t), pairs.get(t - 60)
            if not pair or not prior or t not in mids or t - 60 not in mids:
                continue
            day = datetime.fromtimestamp(t, UTC).date().isoformat()
            days.add(day)
            eligible.add(ticker)
            side = stale_side(pair, prior, mids[t], mids[t - 60])
            if side:
                rows.append(
                    execute(
                        asset,
                        ticker,
                        day,
                        t,
                        side,
                        offer(pair, side),
                        pairs.get(t + 60),
                        pairs.get(t + 120),
                    )
                )
                break
    return (
        rows,
        days,
        dict(
            markets=len(source["markets"]), eligible_markets=len(eligible), **summarize(rows, days)
        ),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prefix", type=Path, help="Shared prefix, e.g. output/sept")
    args = parser.parse_args()
    all_rows, all_days, reports = [], set(), {}
    for asset in ["ETH", "GOLD", "SILVER"]:
        rows, days, reports[asset] = score(
            Path(f"{args.prefix}-{asset}"), Path(f"{args.prefix}-KX{asset}PERP")
        )
        all_rows.extend(rows)
        all_days.update(days)
    reports["pooled"] = summarize(all_rows, all_days)
    write_ledger(Path(f"{args.prefix}-leadlag.csv"), all_rows)
    print(json.dumps(reports, indent=2))
