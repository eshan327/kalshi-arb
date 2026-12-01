"""Collect a fixed seven-day sample of prospective Coin Race decisions and book capacity."""

import argparse
import asyncio
import fcntl
import json
import logging
import time
from pathlib import Path

import pandas as pd
from fixing_live import capture
from fixing_race import live

from core.config import API_BASE_URL, KALSHI_ENV
from data.kalshi_rest import _get_json
from research_signals import scheduled_fee

logger = logging.getLogger(__name__)
FIRST = int(pd.Timestamp("2026-11-27T05:45Z").timestamp())
COUNT = 7 * 96


def settle_recorded(path):
    rows = [json.loads(s) for s in path.read_text().splitlines() if s.strip()]
    if not rows:
        return False
    if time.time() < rows[0]["close"] + 10:
        return True
    decision = next((r for r in rows if r["event"] == "decision"), None)
    if decision is None:
        return False
    tickers = decision["tickers"]
    if any(
        r["event"] == "complete"
        and r.get("net") is not None
        and len(r.get("payouts", {})) == len(tickers)
        for r in rows
    ):
        return False
    payouts = {}
    for ticker in tickers:
        market = _get_json(f"{API_BASE_URL}/markets/{ticker}")["market"]
        if not market.get("result") or market.get("settlement_value_dollars") is None:
            return True
        payouts[ticker] = float(market["settlement_value_dollars"])
    lot = next((r for r in rows if r["event"] == "paper_arrival" and r.get("filled")), None)
    net = 0.0
    if lot:
        y = payouts[lot["ticker"]]
        px = lot["price"]
        net = (y if lot["side"] == "yes" else 1 - y) - px - scheduled_fee(px)
    with path.open("a") as fd:
        fd.write(
            json.dumps(
                {
                    "event": "complete",
                    "received": time.time(),
                    "paper_entries": int(lot is not None),
                    "net": net,
                    "recovered": True,
                    "payouts": {k.rsplit("-", 1)[-1]: v for k, v in payouts.items()},
                }
            )
            + "\n"
        )


async def one(root, cl):
    ticks = root / "fixes" / f"{cl}.jsonl"
    log = root / "decisions" / f"{cl}.jsonl"
    result = await asyncio.gather(
        capture(ticks, cl), asyncio.to_thread(live, ticks, log, cl), return_exceptions=True
    )
    for err in result:
        if isinstance(err, BaseException):
            logger.error("Incomplete observation %s: %r", cl, err)


async def campaign(root):
    (root / "fixes").mkdir(parents=True, exist_ok=True)
    (root / "decisions").mkdir(exist_ok=True)
    with (root / "runner.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        plan = root / "registration.json"
        if not plan.exists():
            plan.write_text(
                json.dumps(
                    {
                        "registered": time.time(),
                        "first_expiry": FIRST,
                        "scheduled": COUNT,
                        "final_expiry": FIRST + (COUNT - 1) * 900,
                    }
                )
                + "\n"
            )
        active = {}
        pending = set((root / "decisions").glob("*.jsonl"))
        for cl in range(FIRST, FIRST + COUNT * 900, 900):
            if cl - 332 <= time.time():
                continue
            await asyncio.sleep(max(0, cl - 390 - time.time()))
            log = root / "decisions" / f"{cl}.jsonl"
            if not log.exists() and not (root / "fixes" / f"{cl}.jsonl").exists():
                task = asyncio.create_task(one(root, cl))
                active[log] = task
                task.add_done_callback(lambda _, dest=log: active.pop(dest, None))
                pending.add(log)
            for file in pending.copy() - active.keys():
                try:
                    if not await asyncio.to_thread(settle_recorded, file):
                        pending.remove(file)
                except Exception:
                    logger.exception("Settlement deferred for %s", file)
        if active:
            await asyncio.gather(*active.values())
        while pending:
            for file in pending.copy():
                try:
                    if not file.exists() or not await asyncio.to_thread(settle_recorded, file):
                        pending.remove(file)
                except Exception:
                    logger.exception("Settlement deferred for %s", file)
            if pending:
                await asyncio.sleep(30)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("directory", type=Path)
    if KALSHI_ENV != "prod":
        raise ValueError("Public production data required")
    asyncio.run(campaign(p.parse_args().directory))
