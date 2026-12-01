"""Record fixed BTC decisions and one-lot paper execution during a local UTC session."""

import fcntl
import hashlib
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import requests
from semester_btc import (
    BOOKS,
    CONFIRM,
    END,
    FIRST,
    PROTOCOL,
    day,
    features,
    fee,
    result_cash,
    score_order,
    signal,
)
from semester_btc_data import instrument, persist, valid_book


def wait_until(timestamp):
    while time.time() < timestamp:
        time.sleep(min(2, max(0, timestamp - time.time())))


def slots(start):
    return range(int(start) + 600, int(start) + 7200, 900)


def book_now(token):
    reply = requests.get(
        "https://clob.polymarket.com/book", params={"token_id": token}, timeout=3
    )
    reply.raise_for_status()
    data = reply.json()
    recv = time.time()
    if data["asset_id"] != token:
        raise ValueError("Unexpected outcome token in external book")
    return {
        "book": valid_book(data["bids"], data["asks"]),
        "observed": int(data["timestamp"]) / 1000,
        "recv": recv,
    }


def fair_from_fixes(points, t, strike):
    from pricing.asian_pricer import prob_levy_tw_binary
    from pricing.vol_estimator import realized_vol_from_price_points

    cutoff = t - 2
    if len(points) != 301 or [int(x[0]) for x in points] != list(
        range(cutoff - 300, cutoff + 1)
    ):
        return None
    vol = realized_vol_from_price_points(points, now_ts=cutoff)
    return (
        prob_levy_tw_binary(points[-1][1], strike - 0.005, vol, 302).p_model
        if vol is not None
        else None
    )


def cf_live(t, strike):
    from backtesting.cf import normalize_cf_history
    from data.kalshi_rest import get_recent_index_values

    rows = normalize_cf_history(get_recent_index_values("BRTI"))
    received = time.time()
    cutoff = t - 2
    points = [
        [int(r["ts"]), r["price"]]
        for r in rows
        if r["ts"].is_integer() and cutoff - 300 <= r["ts"] <= cutoff
    ]
    return {
        "cf": fair_from_fixes(points, t, strike),
        "fixes": points,
        "recv": received,
        "strike": strike,
    }


def current_candle(ticker, t):
    from data.kalshi_rest import candle_close, get_batch_candlesticks

    bars = get_batch_candlesticks([ticker], t - 60, t)[ticker]
    c = next((r for r in bars if r["end_period_ts"] == t), None)
    if c:
        pair = [candle_close(c, side) for side in ("yes_bid", "yes_ask")]
        receipt = time.time()
        if all(v is not None for v in pair):
            b, a = map(float, pair)
            if 0 < b < a < 1:
                return {
                    "pair": [b, a],
                    "recv": receipt,
                    "end": t,
                    "bid": pair[0],
                    "ask": pair[1],
                }
    return None


def inputs(t):
    from data.kalshi_rest import get_open_markets

    op = t - 600
    with ThreadPoolExecutor(2) as pool:
        ext = pool.submit(instrument, op)
        public = pool.submit(get_open_markets, "KXBTC15M")
        pm = ext.result()
        terms = next(
            (
                m
                for m in public.result()
                if datetime.fromisoformat(m["close_time"]).timestamp() == op + 900
                and datetime.fromisoformat(m["open_time"]).timestamp() == op
            ),
            None,
        )
    if (
        pm is None
        or not terms
        or terms.get("strike_type") != "greater_or_equal"
        or terms.get("floor_strike") is None
    ):
        return None
    if "brti" not in terms.get("rules_primary", "").lower():
        return None

    def poll_before(clock):
        wait_until(clock - 4)
        latest = None
        while time.time() < clock - 0.1:
            snap = book_now(pm["up"])
            if snap["recv"] <= clock:
                latest = snap
            time.sleep(0.15)
        if (
            latest
            and clock - 5 <= latest["observed"] <= clock
            and clock - 5 <= latest["recv"] <= clock
        ):
            return latest
        return None

    prior = poll_before(t - 30)
    latest = poll_before(t)
    wait_until(t + 0.05)
    ticker = terms["ticker"]
    with ThreadPoolExecutor(2) as pool:
        ref = pool.submit(cf_live, t, float(terms["floor_strike"]))
        book = pool.submit(current_candle, ticker, t)
        pair = book.result()
        while pair is None and time.time() < t + 8:
            time.sleep(0.4)
            pair = current_candle(ticker, t)
        cf = ref.result()
    return {
        "ticker": ticker,
        "book": pair["pair"] if pair else None,
        "kalshi_bar": pair,
        "pm": latest,
        "prior_pm": prior,
        "cf": cf["cf"],
        "cf_record": cf,
        "condition": pm["condition"],
        "token": pm["up"],
    }


def normalized_depth(raw):
    depth = {}
    for side in ("yes", "no"):
        levels = raw[side + "_dollars"]
        out = []
        for px, q in levels:
            px, q = float(px), float(q)
            if not (0 <= px <= 1 and 0 < q < float("inf")):
                raise ValueError("Invalid Kalshi depth")
            out.append([px, q])
        if not out or len({row[0] for row in out}) != len(out):
            raise ValueError("Missing or duplicate depth")
        depth[side] = sorted(out, reverse=True)
    if depth["yes"][0][0] + depth["no"][0][0] >= 1 - 1e-10:
        raise ValueError("Crossed or locked Kalshi depth")
    return depth


def adjudicate(s, receipt, tape):
    """Reprice the single simulated IOC from its saved book and matching-side tape."""
    levels = receipt["levels"]["no" if s["side"] == "yes" else "yes"]
    remaining = 1.0
    cost = 0.0
    for bid, quantity in levels:
        ask = 1 - bid
        if ask > s["cap"] + 1e-9:
            break
        take = min(remaining, quantity)
        cost += take * ask
        remaining -= take
        if remaining < 1e-9:
            break
    if remaining > 1e-9:
        return {"event": "depth_miss", "price": None}
    fills = sorted(
        (r["ts"], r["id"], r["side"], r["yes"])
        for r in tape
        if receipt["received"] <= r["ts"] < receipt["received"] + 2 and r["qty"] >= 1
    )
    event, price = score_order(s, [1 - cost, cost], fills)
    if price is not None:
        return {
            "event": event,
            "price": price,
            "quantity": 1,
            "fee": fee(price),
            "stress": 0.01,
        }
    return {"event": event, "price": None}


def execute(path, r):
    from math import ceil

    from core.config import API_BASE_URL
    from data.kalshi_rest import _get_json, get_market_trades

    arrival = r["decision"] + 60
    ticker = r["input"]["ticker"]
    orders = {n: b for n, b in r["books"].items() if b["event"] == "submitted"}
    if not orders:
        return
    if "depth" not in r:
        wait_until(arrival)
        start = time.time()
        if start <= arrival + 2:
            raw = _get_json(f"{API_BASE_URL}/markets/{ticker}/orderbook")[
                "orderbook_fp"
            ]
            recv = time.time()
            if recv <= arrival + 2:
                r["depth"] = {
                    "requested": start,
                    "received": recv,
                    "levels": normalized_depth(raw),
                }
                persist(path, r)
        if "depth" not in r:
            for b in orders.values():
                b["event"] = "missed_arrival"
            persist(path, r)
            return
    recv = r["depth"]["received"]
    if "tape" not in r:
        wait_until(recv + 2.5)
        raw = get_market_trades(ticker=ticker, min_ts=arrival, max_ts=ceil(recv + 2))
        rows = []
        for x in raw:
            ts = datetime.fromisoformat(x["created_time"]).timestamp()
            if recv <= ts < recv + 2:
                rows.append(
                    {
                        "ts": ts,
                        "id": x["trade_id"],
                        "side": x["taker_side"],
                        "yes": float(x["yes_price_dollars"]),
                        "qty": float(x["count_fp"]),
                    }
                )
        r["tape"] = {"received": time.time(), "prints": rows}
        persist(path, r)
    for b in orders.values():
        b.update(adjudicate(b["signal"], r["depth"], r["tape"]["prints"]))
    persist(path, r)


def final_value(market, ticker, close, received):
    """Only a finalized, timestamped USD payout can credit either side."""
    if (
        not market
        or market.get("status") != "finalized"
        or market.get("ticker") != ticker
    ):
        return None
    if market.get("settlement_value_dollars") is None or not market.get(
        "settlement_ts"
    ):
        return None
    try:
        ts = datetime.fromisoformat(market["settlement_ts"]).timestamp()
        value = float(market["settlement_value_dollars"])
    except (ValueError, TypeError):
        return None
    if close <= ts <= received and 0 <= value <= 1:
        return value
    return None


def receipt_value(r):
    return final_value(
        r.get("settlement"),
        (r.get("input") or {}).get("ticker"),
        r["decision"] + 300,
        r.get("settlement_receipt", 0),
    )


def settle(root, now):
    from core.config import API_BASE_URL
    from data.kalshi_rest import _get_json

    for path in sorted((root / "paper").glob("*/*.json")):
        r = json.loads(path.read_text())
        if receipt_value(r) is not None or now < r["decision"] + 300:
            continue
        if not any(x.get("event") == "fill" for x in r["books"].values()):
            continue
        ticker = r["input"]["ticker"]
        payload = _get_json(f"{API_BASE_URL}/markets/{ticker}")["market"]
        received = time.time()
        cash = final_value(payload, ticker, r["decision"] + 300, received)
        if cash is None:
            continue
        r["settlement"] = {
            k: payload.get(k)
            for k in (
                "status",
                "result",
                "settlement_ts",
                "settlement_value_dollars",
                "ticker",
            )
        }
        r["settlement_receipt"] = received
        r["outcome"] = cash
        for v in r["books"].values():
            if v["event"] == "fill":
                v["pnl"] = result_cash(cash, v["signal"]["side"], v["price"])
        persist(path, r)


def do_slot(root, t):
    path = root / "paper" / day(t) / f"{t}.json"
    if path.exists():
        r = json.loads(path.read_text())
    else:
        if time.time() > t - 34:
            return
        r = {"decision": t, "outcome": None, "books": {}}
        try:
            snapshot = inputs(t)
            r["input"] = snapshot
            r["decision_receipt"] = time.time()
            if (
                r["decision_receipt"] > t + 12
                or snapshot is None
                or not features(snapshot)
            ):
                r["status"] = "missing_inputs"
            elif (
                os.environ.get("APEX_BTC_MODEL_SHA256") == "capture-only"
                or not (root / "model.json").exists()
            ):
                r["status"] = "capture_only"
            else:
                model_raw = (root / "model.json").read_bytes()
                model = json.loads(model_raw)
                if model["protocol"] != PROTOCOL:
                    raise ValueError("BTC model protocol mismatch")
                r["model_sha256"] = hashlib.sha256(model_raw).hexdigest()
                supervisor_hash = os.environ.get("APEX_BTC_MODEL_SHA256")
                if supervisor_hash and supervisor_hash != r["model_sha256"]:
                    raise ValueError("Supervisor BTC model lock mismatch")
                if t >= CONFIRM and not (root / "freeze.sha256").exists():
                    raise ValueError("Missing pre-confirmation BTC model lock")
                if (root / "freeze.sha256").exists() and (
                    root / "freeze.sha256"
                ).read_text().strip() != r["model_sha256"]:
                    raise ValueError("BTC model checksum differs from study lock")
                r["status"] = "decision"
                for name in BOOKS:
                    s = signal(snapshot, model["coefficients"][name])
                    r["books"][name] = {
                        "signal": s,
                        "event": "submitted" if s["trade"] else "abstain",
                    }
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            requests.RequestException,
        ) as exc:
            r["books"] = {}
            r["status"] = "missing_inputs"
            r["error"] = type(exc).__name__
        persist(path, r)
    if any(b["event"] == "submitted" for b in r["books"].values()):
        try:
            execute(path, r)
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            requests.RequestException,
        ) as exc:
            # A durable depth receipt may be reconciled from the later official tape.
            r["arrival_error"] = type(exc).__name__
            if "depth" not in r:
                for v in r["books"].values():
                    if v["event"] == "submitted":
                        v["event"] = "arrival_error"
            persist(path, r)


def run(root):
    from core.config import KALSHI_ENV

    if KALSHI_ENV != "prod":
        raise ValueError("BTC paper requires production market-data reads")
    root.mkdir(parents=True, exist_ok=True)
    with (root / "paper.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        now = time.time()
        today = int(now) // 86400 * 86400
        # Only recorded entries can settle after a restart. Elapsed executions
        # must stay missed even when an archived quote has become available.
        for path in (root / "paper").glob("*/*.json"):
            r = json.loads(path.read_text())
            if (
                any(v["event"] == "submitted" for v in r["books"].values())
                and r["decision"] + 62 < now
            ):
                if "depth" in r:
                    execute(path, r)
                else:
                    for v in r["books"].values():
                        if v["event"] == "submitted":
                            v["event"] = "missed_arrival"
                    persist(path, r)
        settle(root, now)
        if not FIRST <= today < END or now > today + 7200:
            return
        for t in slots(today):
            if time.time() > t + 62:
                continue
            wait_until(t - 50)
            do_slot(root, t)
            settle(root, time.time())
        wait_until(today + 7210)
        settle(root, time.time())


def status(root, now):
    start = CONFIRM if now >= CONFIRM else FIRST
    phase = "confirmation" if now >= CONFIRM else "development"
    books = {
        name: {
            "fills": 0,
            "decisions": 0,
            "misses": 0,
            "abstentions": 0,
            "pending": 0,
            "realized": 0.0,
            "daily": {},
        }
        for name in BOOKS
    }
    coverage = {}
    paired = {}
    for op in range(start, min(int(now) // 86400 * 86400 + 86400, END), 86400):
        date = day(op)
        daily = {"scheduled": 0, "observed": 0, "missed": 0, "pending": 0}
        sums = {n: 0.0 for n in BOOKS}
        pending = set()
        for t in slots(op):
            if t + 12 > now:
                continue
            daily["scheduled"] += 1
            path = root / "paper" / date / f"{t}.json"
            r = json.loads(path.read_text()) if path.is_file() else {}
            if r.get("status") != "decision" or set(r.get("books", {})) != set(BOOKS):
                daily["missed"] += 1
                continue
            events = {b["event"] for b in r["books"].values()}
            if events <= {"abstain", "fill", "depth_miss", "limit_miss", "print_miss"}:
                daily["observed"] += 1
            else:
                daily["missed"] += 1
            slot_pending = False
            for n, v in r["books"].items():
                b = books[n]
                b["decisions"] += 1
                event = v["event"]
                if event == "abstain":
                    b["abstentions"] += 1
                elif event == "fill":
                    b["fills"] += 1
                    cash = receipt_value(r)
                    if cash is None:
                        pending.add(n)
                        b["pending"] += 1
                        slot_pending = True
                    else:
                        pnl = result_cash(cash, v["signal"]["side"], v["price"])
                        sums[n] += pnl
                        b["realized"] += pnl
                elif event == "submitted" and (now <= t + 62 or "depth" in r):
                    pending.add(n)
                    b["pending"] += 1
                    slot_pending = True
                else:
                    b["misses"] += 1
            daily["pending"] += int(slot_pending)
        if not daily["scheduled"]:
            continue
        coverage[date] = daily
        for n in BOOKS:
            books[n]["daily"][date] = None if n in pending else round(sums[n], 8)
        paired[date] = (
            None if pending else round(sums["challenger"] - sums["baseline"], 8)
        )
    for b in books.values():
        b["realized"] = round(b["realized"], 8)
        b["net"] = None if b["pending"] else b["realized"]
        b["equity"] = None if b["pending"] else round(1000 + b["realized"], 8)
    return {
        "as_of": now,
        "phase": phase,
        "scheduled": sum(x["scheduled"] for x in coverage.values()),
        "missing_windows": sum(x["missed"] for x in coverage.values()),
        "coverage": coverage,
        "books": books,
        "paired_daily": paired,
    }


def verify(root, *, diagnostic_registration=None):
    """Reconstruct each decision, capped fill and cash amount using only local receipts."""
    import math

    errors = []
    checked = 0
    amounts = 0
    model_path = root / "model.json"
    raw = model_path.read_bytes() if model_path.exists() else None
    model = json.loads(raw) if raw else None
    checksum = hashlib.sha256(raw).hexdigest() if raw else None
    lock = root / "freeze.sha256"
    if lock.exists() and lock.read_text().strip() != checksum:
        errors.append("Frozen BTC model checksum mismatch")

    def require(ok, why):
        if not ok:
            raise ValueError(why)

    # The semester operator always calls this without an override. Only an
    # explicitly supplied pre-registration can verify an off-schedule smoke.
    registered = diagnostic_registration or {}
    for p in sorted((root / "paper").glob("*/*.json")):
        checked += 1
        try:
            r = json.loads(p.read_text())
            t = r["decision"]
            require(
                p.parent.name == day(t)
                and int(p.stem) == t
                and (
                    (FIRST <= t < END and t in slots(t // 86400 * 86400))
                    or (
                        registered.get("decision") == t
                        and registered.get("registered", t) >= 0
                        and registered.get("registered", t) < t - 35
                    )
                ),
                "invalid slot",
            )
            if r["status"] != "decision":
                require(not r["books"], "order without decision")
                continue
            require(raw and model and r["model_sha256"] == checksum, "model identity")
            x = r["input"]
            require(set(r["books"]) == set(BOOKS), "incomplete matched books")
            receipt = r["decision_receipt"]
            require(t <= receipt <= t + 12, "decision clock")
            for obs, clock in [(x["prior_pm"], t - 30), (x["pm"], t)]:
                require(
                    clock - 5 <= obs["recv"] <= clock
                    and clock - 5 <= obs["observed"] <= clock,
                    "external clock",
                )
                require(0 < obs["book"][0] < obs["book"][1] < 1, "external quote")
            bar = x["kalshi_bar"]
            require(
                t <= bar["recv"] <= receipt
                and bar["end"] == t
                and x["book"] == [float(bar["bid"]), float(bar["ask"])]
                and 0 < x["book"][0] < x["book"][1] < 1,
                "decision bar",
            )
            cf = x["cf_record"]
            require(t - 2 <= cf["recv"] <= receipt, "benchmark clock")
            prob = fair_from_fixes(cf["fixes"], t, cf["strike"])
            require(
                prob is not None and math.isclose(x["cf"], prob, abs_tol=1e-12),
                "benchmark price",
            )
            if r.get("depth"):
                d = r["depth"]
                require(
                    t + 60 <= d["requested"] <= d["received"] <= t + 62, "depth receipt"
                )
                require(
                    d["levels"]
                    == normalized_depth(
                        {k + "_dollars": v for k, v in d["levels"].items()}
                    ),
                    "invalid depth",
                )
            if r.get("tape"):
                d = r["depth"]
                require(
                    r["tape"]["received"] >= d["received"] + 2,
                    "incomplete tape interval",
                )
                seen = set()
                for tr in r["tape"]["prints"]:
                    require(
                        tr["side"] in ("yes", "no")
                        and 0 <= tr["yes"] <= 1
                        and tr["qty"] > 0
                        and tr["id"] not in seen
                        and d["received"] <= tr["ts"] < d["received"] + 2,
                        "invalid print",
                    )
                    seen.add(tr["id"])
            for name, v in r["books"].items():
                expected = signal(x, model["coefficients"][name])
                require(v["signal"] == expected, "decision mismatch")
                event = v["event"]
                if event == "abstain":
                    require(not expected["trade"], "unexpected abstention")
                    continue
                require(expected["trade"], "unearned trade")
                if event in ("arrival_error", "missed_arrival", "submitted"):
                    require(
                        v.get("price") is None
                        and (
                            event == "submitted" or not ("depth" in r and "tape" in r)
                        ),
                        "unobserved price",
                    )
                    continue
                ev = adjudicate(expected, r["depth"], r["tape"]["prints"])
                require(
                    all(v.get(k) == z for k, z in ev.items()), "fill or fees mismatch"
                )
                if event == "fill":
                    amounts += 1
                    cash = receipt_value(r)
                    if cash is None:
                        require(
                            r.get("outcome") is None and v.get("pnl") is None,
                            "unfinalized cash entry",
                        )
                    else:
                        require(
                            cash is not None
                            and r["outcome"] == cash
                            and r["settlement_receipt"] >= t + 300
                            and v.get("pnl")
                            == result_cash(r["outcome"], expected["side"], ev["price"]),
                            "settlement mismatch",
                        )
        except (KeyError, TypeError, ValueError, OSError) as exc:
            errors.append(f"{p.parent.name}/{p.name}: {exc}")
    return {
        "ok": not errors,
        "errors": errors,
        "receipts": checked,
        "fills_verified": amounts,
        "model_sha256": checksum,
    }
