"""Prospectively record CF fixes and the published opening averages for a five-way race."""

import argparse
import asyncio
import json
import time
from pathlib import Path

from coin_race import COINS

from core.config import KALSHI_ENV
from core.markets import MARKET_PROFILES
from data.kalshi_ws import command, connect


async def capture(out, close):
    if KALSHI_ENV != "prod":
        raise ValueError("Use production market data")
    ids = {MARKET_PROFILES[c].index_id: c for c in COINS}
    with out.open("x", buffering=1) as f:
        f.write(json.dumps({"event": "start", "received": time.time(), "close": close}) + "\n")
        while time.time() < close + 2:
            try:
                async with await connect() as ws:
                    await command(
                        ws, "subscribe", channels=["cfbenchmarks_value"], index_ids=list(ids)
                    )
                    while time.time() < close + 2:
                        row = json.loads(await asyncio.wait_for(ws.recv(), timeout=5))
                        if row.get("type") == "error":
                            raise ValueError(str(row))
                        if row.get("type") != "cfbenchmarks_value":
                            continue
                        m = row["msg"]
                        coin = ids.get(m["index_id"])
                        if not coin:
                            continue
                        raw = json.loads(m["data"])
                        f.write(
                            json.dumps(
                                {
                                    "coin": coin,
                                    "received": time.time(),
                                    "ts": float(raw["time"]) / 1000,
                                    "value": float(raw["value"]),
                                    "average": m.get("last_60s_windowed_average_15min"),
                                }
                            )
                            + "\n"
                        )
            except (OSError, TimeoutError, ConnectionError) as e:
                f.write(
                    json.dumps(
                        {"event": "reconnect", "received": time.time(), "error": type(e).__name__}
                    )
                    + "\n"
                )
                await asyncio.sleep(0.5)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("out", type=Path)
    p.add_argument("close", type=int)
    a = p.parse_args()
    asyncio.run(capture(a.out, a.close))
