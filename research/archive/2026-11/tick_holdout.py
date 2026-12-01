"""Replay the frozen fast lead-lag and final-minute rules on pinned BTC snapshots."""

import argparse
import hashlib
import json
import math
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path

import requests
from holdout import execute, offer, stale_side, summarize, write_ledger

from core.config import KALSHI_ENV
from core.markets import parse_iso8601_to_epoch
from data.kalshi_rest import get_historical_cutoff, get_settled_markets

NS = 10**9
REPO = "narutowindy/kalshiBTC15min"
REVISION = "6c729b59f42e002fc8fe9dce2fe5abbda86a1d11"
PERIODS = {"fast": ("2026-07-13", "2026-08-31"), "fixing": ("2026-09-12", "2026-09-30")}


def verified(body, file):
    if len(body) != file["size"]:
        return False
    expected = file.get("lfs", {}).get("sha256")
    if expected:
        return hashlib.sha256(body).hexdigest() == expected
    header = f"blob {len(body)}".encode() + bytes(1)
    return hashlib.sha1(header + body).hexdigest() == file["blobId"]


def fetch(root):
    """Cache the two pinned recorder topics and public contract terms."""
    if KALSHI_ENV != "prod":
        raise ValueError("Use KALSHI_ENV=prod for the historical contract directory")
    root.mkdir(parents=True, exist_ok=True)
    base = "https://huggingface.co"
    response = requests.get(
        f"{base}/api/datasets/{REPO}/revision/{REVISION}", params={"blobs": "true"}, timeout=30
    )
    response.raise_for_status()
    for file in response.json()["siblings"]:
        parts = file["rfilename"].split("/")
        if len(parts) != 3 or parts[0] not in {"kalshi", "brti"}:
            continue
        topic, partition, name = parts
        day = partition.removeprefix("date=")
        if not any(a <= day <= b for a, b in PERIODS.values()):
            continue
        path = root / day / topic / name
        if path.exists() and verified(path.read_bytes(), file):
            continue
        response = requests.get(
            f"{base}/datasets/{REPO}/resolve/{REVISION}/{file['rfilename']}", timeout=60
        )
        response.raise_for_status()
        if not verified(response.content, file):
            raise ValueError(f"Archive checksum mismatch: {path}")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(response.content)
    terms_file = root / "markets.json"
    original_terms = "5d3637ad8473530a4cb3b084ba6899eeadc08e9117faae24abea8913f3e513e2"
    if (
        terms_file.exists()
        and hashlib.sha256(terms_file.read_bytes()).hexdigest() == original_terms
    ):
        return
    cutoff = parse_iso8601_to_epoch(get_historical_cutoff()["market_settled_ts"])
    terms = get_settled_markets(
        "KXBTC15M",
        min_close_ts=parse_iso8601_to_epoch("2026-07-13T00:00:00Z"),
        archival_cutoff_ts=cutoff,
    )
    fields = (
        "ticker",
        "open_time",
        "close_time",
        "floor_strike",
        "strike_type",
        "result",
        "settlement_ts",
    )
    selected = [
        {k: r.get(k) for k in fields}
        for r in terms
        if "2026-07-13" <= r["close_time"][:10] <= "2026-10-01"
    ]
    (root / "markets.json").write_text(json.dumps(selected))


def second(ns):
    """First integer second when the observation is knowable."""
    return (ns + NS - 1) // NS


def day_data(con, day):
    invalid = []
    for topic in ["kalshi", "brti"]:
        manifest = json.loads((day / topic / "manifest.json").read_text())
        if not manifest["verify_ok"]:
            raise ValueError(f"Unverified partition {day}/{topic}")
        for interval in manifest.get("producer_health", {}).get("book_invalid_intervals", []):
            invalid.append((interval["from_ns"], interval.get("to_ns") or 2**63 - 1))
    quote_path = str(day / "kalshi/part-000.parquet")
    book = defaultdict(dict)
    for market, ts, recv, bid, ask, nb, na, strike in con.execute(
        """
        select market, ts_ns, recv_ts_ns, yes_bid, yes_ask, no_bid, no_ask, strike_price
        from read_parquet(?) order by greatest(ts_ns,recv_ts_ns), recv_ts_ns
    """,
        [quote_path],
    ).fetchall():
        ready = second(max(ts, recv))
        # Retain invalid updates so searches cannot reach back across them.
        valid = (
            None not in (bid, ask, nb, na)
            and 0 <= bid < ask <= 1
            and 0 <= nb < na <= 1
            and abs(nb + ask - 1) < 1e-7
            and abs(na + bid - 1) < 1e-7
        )
        book[market][ready] = (min(ts, recv), (bid, ask) if valid else None, strike)
    ref_path = str(day / "brti/part-000.parquet")
    spot, fixes = {}, defaultdict(list)
    for ts, recv, value in con.execute(
        """
        select ts_ns, recv_ts_ns, value from read_parquet(?)
        where value > 0 order by greatest(ts_ns,recv_ts_ns), recv_ts_ns
    """,
        [ref_path],
    ).fetchall():
        ready = second(max(ts, recv))
        src = ts // NS
        if ready - src <= 2:
            old = spot.get(ready)
            if old is None or ts >= old[0]:
                spot[ready] = (ts, value)
        fixes[src].append((ready, value))
    return book, spot, fixes, invalid


def current(series, t):
    for s in (t, t - 1, t - 2):
        if s in series:
            tick = series[s]
            return tick if t * NS - tick[0] <= 2 * NS else None
    return None


def book_at(quotes, t, bad):
    return None if t in bad else current(quotes, t)


def projected(fixes, t, close):
    known = []
    for s in range(close - 59, t + 1):
        available = [value for ready, value in fixes.get(s, ()) if ready <= t]
        if available:
            known.append((s, available[-1]))
    if len(known) < 42 or t - known[-1][0] > 2:
        return None
    return (sum(v for _, v in known) + (60 - len(known)) * known[-1][1]) / 60


def replay(root, con, markets, rule):
    first, last = PERIODS[rule]
    rows = {1: [], 2: []}
    days, seen, eligible = set(), set(), set()
    counts = Counter()
    for day in sorted(root.glob("2026-*")):
        if not first <= day.name <= last or not all(
            (day / k / "part-000.parquet").exists() for k in ("brti", "kalshi")
        ):
            continue
        days.add(day.name)
        start = int(datetime.fromisoformat(day.name).replace(tzinfo=UTC).timestamp())
        book, spot, fixes, invalid = day_data(con, day)
        bad = set()
        for a, b in invalid:
            bad.update(range(max(start, a // NS), min(start + 86400, second(b) + 3)))
        for ticker, quotes in book.items():
            m = markets.get(ticker)
            if not m:
                counts["unmatched_recorded_ids"] += 1
                continue
            close, opened = (
                int(datetime.fromisoformat(m[k]).timestamp()) for k in ("close_time", "open_time")
            )
            if close - opened != 900:
                continue
            seen.add(ticker)

            begin, end = max(opened + 5, start), min(close - 60, start + 86399)
            times = range(begin, end + 1) if rule == "fast" else (close - 15,)
            for t in times:
                if not start <= t < start + 86400 or t in bad:
                    continue
                q = book_at(quotes, t, bad)
                if not q or not q[1]:
                    continue
                if rule == "fast":
                    prior, s1, s0 = (
                        book_at(quotes, t - 5, bad),
                        current(spot, t),
                        current(spot, t - 5),
                    )
                    if (
                        not prior
                        or not prior[1]
                        or not s1
                        or not s0
                        or any(x in bad for x in range(t - 5, t + 1))
                    ):
                        continue
                    eligible.add(ticker)
                    side = stale_side(q[1], prior[1], s1[1], s0[1])
                    if side is None:
                        continue
                else:
                    if any(x in bad for x in range(close - 59, t + 1)):
                        continue
                    projected_price = projected(fixes, t, close)
                    strike = q[2]
                    if (
                        projected_price is None
                        or not strike
                        or not m.get("floor_strike")
                        or not math.isclose(strike, float(m["floor_strike"]), abs_tol=0.005)
                    ):
                        continue
                    eligible.add(ticker)
                    move = (projected_price / strike - 1) * 10000
                    side = "yes" if move > 0 else "no"
                    if abs(move) < 2 or offer(q[1], side) > 0.950000001:
                        continue
                limit = offer(q[1], side)
                for latency, ledger in rows.items():
                    entry = book_at(quotes, t + latency, bad)
                    exit_ = book_at(quotes, t + latency + 15, bad) if rule == "fast" else None
                    ledger.append(
                        execute(
                            "BTC",
                            ticker,
                            day.name,
                            t,
                            side,
                            limit,
                            entry[1] if entry else None,
                            exit_[1] if exit_ else None,
                            settlement=m["result"],
                            hold_to_settlement=rule == "fixing",
                        )
                    )
                break
    report = dict(matched_markets=len(seen), eligible_markets=len(eligible), **counts)
    for latency, events in rows.items():
        if len({r["ticker"] for r in events}) != len(events):
            raise ValueError("Duplicate decision for a market")
        report[f"{latency}s"] = summarize(events, days)
        write_ledger(root / f"{rule}-{latency}s.csv", events)
    return report


if __name__ == "__main__":
    import duckdb

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--fetch", action="store_true", help="Verify and fetch pinned inputs")
    args = parser.parse_args()
    if args.fetch:
        fetch(args.root)
    markets = {m["ticker"]: m for m in json.loads((args.root / "markets.json").read_text())}
    con = duckdb.connect()
    print(json.dumps({r: replay(args.root, con, markets, r) for r in ["fast", "fixing"]}, indent=2))
