"""Record the committed bucket rule in real time using public data and simulated fills."""

import argparse
import fcntl
import json
import logging
import time
from pathlib import Path

import numpy as np
import pandas as pd
from panel_data import epoch
from panel_depth import sweep
from panel_features import PRIMARY
from panel_search import fees, predict

from core.config import API_BASE_URL, KALSHI_ENV
from data.kalshi_rest import _get_json, get_batch_candlesticks, get_open_markets

logger = logging.getLogger(__name__)


def run(out, decision=None, resume=False):
    if KALSHI_ENV != "prod":
        raise ValueError("Expected production data")
    here = Path(__file__).parent
    rule = json.loads((here / "panel_selection.json").read_text())["policy"]
    if (
        rule["method"] != "bucket"
        or rule["volume"]
        or rule["entry"] != "cross"
        or rule["exit"] != "settle"
    ):
        raise ValueError("Unsupported paper policy")
    cal = np.zeros(1200)
    for k, v in json.loads((here / "panel_calibration.json").read_text()).items():
        cal[int(k)] = v
    if decision is None:
        decision = next_decision(rule["h"])
    close = decision + rule["h"] * 60

    def wait(t):
        while time.time() < t:
            time.sleep(min(10, max(0, t - time.time())))

    def save(h, event, **data):
        h.write(json.dumps(dict(received=time.time(), event=event, **data)) + "\n")
        h.flush()

    with out.open("a" if resume else "x") as file:
        if not resume:
            save(file, "registered", decision=decision, close=close)
        wait(decision - 15)
        assets = {}
        for coin in PRIMARY:
            for m in get_open_markets("KX" + coin + "15M"):
                if epoch(m["close_time"]) == close:
                    assets[m["ticker"]] = coin
        wait(decision + 1)
        pending = set(assets)
        orders = {}
        while pending and time.time() < decision + 45:
            batch = get_batch_candlesticks(sorted(pending), decision - 60, decision)
            for ticker, bars in batch.items():
                if ticker not in pending:
                    continue
                bar = next((c for c in bars if c["end_period_ts"] == decision), None)
                if not bar:
                    continue
                coin = assets[ticker]
                a = (bar.get("yes_ask") or {}).get("close_dollars")
                b = (bar.get("yes_bid") or {}).get("close_dollars")
                if a is None or b is None:
                    continue
                ask, bid = float(a), float(b)
                pending.remove(ticker)
                if not 0 < bid < ask < 1:
                    save(file, "no_two_sided_quote", ticker=ticker, bid=bid, ask=ask)
                    continue
                f = pd.DataFrame(
                    [
                        {
                            "h": rule["h"],
                            "metal": int(coin == "COPPER"),
                            "mid": np.float32((ask + bid) / 2),
                            "decision_ask": np.float32(ask),
                            "decision_bid": np.float32(bid),
                        }
                    ]
                )
                edges, p = predict("bucket", cal, f)
                e = edges["cross", "settle"][0]
                s = int(e[1] > e[0])
                side = ("yes", "no")[s]
                take = bool(
                    ask - bid <= rule["spread"] + 1e-7
                    and e[s] > rule["edge"] + 1e-9
                    and time.time() < decision + 60
                )
                save(
                    file,
                    "decision",
                    ticker=ticker,
                    side=side,
                    signal=take,
                    bid=bid,
                    ask=ask,
                    prob=float(p[0]),
                    edge=float(e[s]),
                )
                if take:
                    orders[ticker] = side
            if pending:
                time.sleep(1)
        for ticker in sorted(pending):
            save(file, "no_published_bar", ticker=ticker)
        for coin in sorted(set(PRIMARY) - set(assets.values())):
            save(file, "no_market", coin=coin)
        wait(decision + 60)
        fills = {}
        for ticker, side in orders.items():
            if time.time() > decision + 65:
                save(file, "missed_arrival", ticker=ticker, side=side)
                continue
            snap = _get_json(f"{API_BASE_URL}/markets/{ticker}/orderbook")["orderbook_fp"]
            levels = snap[("no" if side == "yes" else "yes") + "_dollars"]
            price = (
                sweep({float(k) * 100: float(v) for k, v in levels})
                if time.time() <= decision + 65
                else np.nan
            )
            save(
                file,
                "paper_entry",
                ticker=ticker,
                side=side,
                price=float(price) if np.isfinite(price) else None,
            )
            if np.isfinite(price):
                fills[ticker] = price
        if not fills:
            save(file, "complete", entries=0, net=0)
            return
        wait(close + 10)
        remaining = set(fills)
        net = 0.0
        while remaining and time.time() < close + 300:
            for ticker in list(remaining):
                m = _get_json(f"{API_BASE_URL}/markets/{ticker}")["market"]
                y = m.get("result")
                if y not in ("yes", "no"):
                    continue
                pnl = float(y == orders[ticker]) - fills[ticker] - float(fees(fills[ticker]))
                net += pnl
                remaining.remove(ticker)
                save(file, "settlement", ticker=ticker, result=y, net=pnl)
            if remaining:
                time.sleep(5)
        save(
            file,
            "complete",
            entries=len(fills),
            net=net if not remaining else None,
            pending=sorted(remaining),
        )


def next_decision(horizon):
    now = time.time()
    t = int(now) // 900 * 900 + (15 - horizon) * 60
    return t if now < t else t + 900


def reconcile(path):
    """Finalize only recorded fills. A missed arrival is never reconstructed."""
    with path.open() as fh:
        records = [json.loads(line) for line in fh if line.strip()]
    if not records:
        return False
    if records[-1]["event"] == "complete" and records[-1].get("net") is not None:
        return False
    if records[0]["close"] + 10 > time.time():
        return True
    fills = {
        r["ticker"]: r for r in records if r["event"] == "paper_entry" and r["price"] is not None
    }
    settled = {r["ticker"]: r["net"] for r in records if r["event"] == "settlement"}
    with path.open("a", buffering=1) as fh:

        def save(event, **fields):
            fh.write(json.dumps({"received": time.time(), "event": event, **fields}) + "\n")

        for ticker in fills.keys() - settled.keys():
            m = _get_json(f"{API_BASE_URL}/markets/{ticker}")["market"]
            if m.get("result") not in ("yes", "no"):
                continue
            lot = fills[ticker]
            net = float(m["result"] == lot["side"]) - lot["price"] - float(fees(lot["price"]))
            settled[ticker] = net
            save("settlement", ticker=ticker, result=m["result"], net=net)
        if fills.keys() == settled.keys():
            save("complete", entries=len(fills), net=sum(settled.values()), recovered=True)
            return False
    return True


def continuous(directory):
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "runner.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        rule = json.loads(Path(__file__).with_name("panel_selection.json").read_text())["policy"]
        pending = set(directory.glob("*.jsonl"))
        while True:
            decision = next_decision(rule["h"])
            path = directory / f"{decision}.jsonl"
            for prior in pending.copy() - {path}:
                try:
                    if not reconcile(prior):
                        pending.remove(prior)
                except Exception:
                    logger.exception("Incomplete paper reconciliation: %s", prior)
            try:
                if not path.exists():
                    run(path, decision)
                else:
                    rows = path.read_text().splitlines()
                    if len(rows) == 1 and json.loads(rows[0]).get("event") == "registered":
                        run(path, decision, resume=True)
            except Exception:
                logger.exception("Paper cycle incomplete: %s", path)
            if path.exists():
                pending.add(path)
            time.sleep(max(1, decision + 1 - time.time()))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "receipt", type=Path, help="New receipt filename or, in continuous mode, a directory"
    )
    p.add_argument("--continuous", action="store_true")
    args = p.parse_args()
    if args.continuous:
        continuous(args.receipt)
    else:
        run(args.receipt)
