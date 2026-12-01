"""Daily Kalshi Perps paper study. The five legacy books keep their own journal."""

import fcntl
import gzip
import hashlib
import json
import math
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd
import requests
import semester_calendar as calendar
from signal_grid.context import DVOL
from signal_grid.data import PERPS, stamp
from signal_grid.ensembles import portfolios
from signal_grid.paper import (
    FEE,
    STRESS,
    daily_rates,
    depth,
    execution,
    published_close,
    save,
)
from signal_grid.perps import DAY, weights

from data.kalshi_perps import get_perps_pages
from perps_backtest import _missing_funding

FIRST = date.fromisoformat(calendar.FIRST)
CONFIRM = date.fromisoformat(calendar.CONFIRM)
LIQUIDATE = date.fromisoformat(calendar.LIQUIDATE)
MODELS = ("primary", "trend", "iv", "btc", "cash")
STARTING_CASH = calendar.STARTING_EQUITY
ALL_COSTS = FEE + STRESS


def arrival(day):
    return stamp(day.isoformat()) + 60


def _read(path):
    return json.loads(path.read_text())


def signal_weights(close, iv):
    """Use exactly the registered two-day paper lag on daily targets."""
    move = np.log(close).diff(56)
    shock = pd.DataFrame({c: iv.reindex(close.index).diff(3) for c in close})
    trend = weights(move.shift(), "directional", 1)
    volatility = weights(shock.where(close.notna()).shift(), "directional", 1)
    combo = portfolios({"trend": trend, "iv": volatility}, close, {"risk_trend+iv"})
    primary = combo["risk_trend+iv"].shift()
    btc = primary * 0
    btc["BTC"] = primary.sum(axis=1)
    return {
        "primary": primary,
        "trend": trend.shift(),
        "iv": volatility.shift(),
        "btc": btc,
        "cash": primary * 0,
    }


@lru_cache(maxsize=2)
def _verified(filename, digest):
    data = gzip.decompress(Path(__file__).with_name(filename).read_bytes())
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("Invalid Perps source digest: " + filename)
    return json.loads(data)


def _seed():
    return _verified(
        "semester_perps_seed.json.gz",
        "1f09d7c9dd729d031227f6c0ccdd817abbf2cad3a726e767ff94dfa2635036d1",
    )


def historical_inputs():
    seed = pd.DataFrame(_seed()["rows"]).set_index("day")
    return seed[list(PERPS)], seed.DVOL


def contract_sizes():
    return _seed()["units"]


def prepare(day, root):
    t = arrival(day) - 60
    last = t - 2 * DAY
    base, base_iv = historical_inputs()
    idx = np.arange(last - 121 * DAY, t + 1, DAY)
    close = base.reindex(idx)
    # The two future rows remain unknown during sizing and model calculation.
    close.loc[last + DAY :] = np.nan
    for clock in idx[idx <= last]:
        if clock in base.index and close.loc[clock].notna().all():
            continue
        d = str(pd.Timestamp(clock, unit="s").date())
        cache = root / "perps" / "inputs" / (d + ".json")
        if not cache.exists():
            with ThreadPoolExecutor(4) as pool:
                prices = dict(
                    zip(
                        PERPS,
                        pool.map(
                            lambda c, d=d: published_close(
                                c, d, cache=root / "perps" / "archive"
                            ),
                            PERPS,
                        ),
                        strict=True,
                    )
                )
            save(cache, prices)
        close.loc[clock] = _read(cache)
    iv = base_iv.reindex(idx)
    missing = iv.loc[:last].isna()
    if missing.any():
        r = requests.get(
            DVOL,
            params={
                "currency": "BTC",
                "resolution": "1D",
                "start_timestamp": int(missing[missing].index.min()) * 1000,
                "end_timestamp": (last + DAY) * 1000 - 1,
            },
            timeout=20,
        )
        r.raise_for_status()
        response = r.json()["result"]
        if response.get("continuation"):
            raise ValueError("Incomplete BTC DVOL history")
        for row in response["data"]:
            at = int(row[0]) // 1000
            if at in idx and at <= last:
                iv.at[at] = float(row[4])
    observed = close.loc[:last].copy()
    observed["DVOL"] = iv.loc[:last]
    if not np.isfinite(observed).all().all() or (observed <= 0).any().any():
        raise ValueError("Incomplete verified close/DVOL inputs")
    records = observed.reset_index(names="day").to_dict("records")
    model = _model_from_inputs(day, records)
    source = root / "perps" / "inputs" / (model["inputs_sha256"] + ".json")
    if not source.exists():
        save(source, records)
    return {"recorded": time.time(), **model}


def _input_hash(rows):
    return hashlib.sha256(
        json.dumps(rows, sort_keys=True, allow_nan=False).encode()
    ).hexdigest()


def _model_from_inputs(day, rows):
    t = arrival(day) - 60
    last = t - 2 * DAY
    idx = np.arange(last - 121 * DAY, t + 1, DAY)
    frame = pd.DataFrame(rows).set_index("day")
    if (
        list(frame.index) != idx[:-2].tolist()
        or set(frame.columns) != {*PERPS, "DVOL"}
        or not np.isfinite(frame).all().all()
        or (frame <= 0).any().any()
    ):
        raise ValueError("Incomplete or out-of-clock Perps input history")
    frame = frame.reindex(idx)
    close = frame[list(PERPS)]
    return {
        "arrival": t + 60,
        "as_of": last,
        "inputs_sha256": _input_hash(rows),
        "reference": close.loc[last].mul(pd.Series(contract_sizes())).to_dict(),
        "weights": {
            k: g.loc[t].to_dict() for k, g in signal_weights(close, frame.DVOL).items()
        },
    }


def audit_decision(root, day):
    """Verify the decision clock, source digest, model outputs and original lot orders."""
    base, at = Path(root) / "perps", arrival(day)
    dec = _read(base / day.isoformat() / "decision.json")
    if dec["arrival"] != at:
        raise ValueError("Unexpected Perps decision clock")
    if dec.get("status") == "missed_decision":
        if dec["recorded"] < at or dec["orders"]:
            raise ValueError("Invalid missed Perps decision")
        return True
    if not math.isfinite(dec["recorded"]) or dec["recorded"] >= at:
        raise ValueError("Late Perps decision receipt")
    if day < LIQUIDATE:
        digest = dec.get("inputs_sha256", "")
        if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise ValueError("Invalid Perps input digest")
        rows = _read(base / "inputs" / (digest + ".json"))
        if _input_hash(rows) != digest:
            raise ValueError("Perps source records differ from the decision digest")
        derived = _model_from_inputs(day, rows)
        if any(dec.get(k) != v for k, v in derived.items()):
            raise ValueError(
                "Perps source records do not reproduce the registered forecast"
            )
    elif dec.get("status") != "liquidation":
        raise ValueError("Liquidation date has a non-liquidation decision")
    prior = _previous(base, day)
    orders = {
        lane: targets_before_arrival(
            prior.get(lane, {}), dec.get("weights"), dec.get("reference"), closing
        )
        for lane, closing in _lanes(day, prior).items()
    }
    if dec["orders"] != orders:
        raise ValueError(
            "Perps registered target lots differ from the reproduced decision"
        )
    return True


def empty_book():
    return {
        "lots": dict.fromkeys(PERPS, 0),
        "cash_by_asset": dict.fromkeys(PERPS, 0.0),
        "value_by_asset": dict.fromkeys(PERPS, 0.0),
        "equity": STARTING_CASH,
    }


def levels(book, side):
    try:
        rows = [(float(p), int(float(q))) for p, q in (book or {}).get(side, [])]
    except (TypeError, ValueError, OverflowError):
        return []
    return sorted(
        [(p, q) for p, q in rows if math.isfinite(p) and p > 0 and q > 0],
        reverse=side == "bids",
    )


def liquidation_value(qty, book):
    if not qty:
        return 0.0
    bids, asks = levels(book, "bids"), levels(book, "asks")
    if not bids or not asks or bids[0][0] > asks[0][0]:
        return None
    remaining, value = abs(qty), 0.0
    for p, n in bids if qty > 0 else asks:
        take = min(remaining, n)
        value += take * p
        remaining -= take
        if not remaining:
            return math.copysign(value, qty) - ALL_COSTS * value
    return None


def valuation(lots, cash, books):
    values = {}
    gross = 0.0
    for c in PERPS:
        book = books.get(c, {})
        value = liquidation_value(lots[c], book)
        values[c] = cash[c] + value if value is not None else None
        if lots[c] and value is not None:
            gross += abs(lots[c]) * levels(book, "asks")[0][0]
    if any(v is None for v in values.values()):
        return None, None, values
    return STARTING_CASH + sum(values.values()), gross, values


def transaction_support(trades, at):
    seen = set()
    tape = {c: [] for c in PERPS}
    for row in trades:
        c = (
            row.get("ticker", row.get("market_ticker", ""))
            .removeprefix("KX")
            .removesuffix("PERP")
        )
        if c not in tape or row.get("is_block_trade") or row["trade_id"] in seen:
            continue
        seen.add(row["trade_id"])
        ts = pd.Timestamp(row["created_time"]).timestamp()
        if at <= ts <= at + 66:
            tape[c].append(
                [ts, row["taker_side"], float(row["price"]), int(float(row["count"]))]
            )
    return tape


def targets_before_arrival(previous, weights_by_model, reference, closing):
    chosen = {}
    for k in MODELS:
        old = previous.get(k, empty_book())
        equity = old["equity"]
        cap = min(STARTING_CASH, max(0.0, equity)) if equity is not None else 0.0
        if closing:
            wanted = dict.fromkeys(PERPS, 0)
        elif not weights_by_model or equity is None:
            wanted = dict(old["lots"])
        elif k == "btc":
            signed = sum(chosen["primary"]["target"][c] * reference[c] for c in PERPS)
            wanted = dict.fromkeys(PERPS, 0)
            wanted["BTC"] = math.trunc(max(-cap, min(cap, signed)) / reference["BTC"])
        else:
            wanted = {
                c: math.trunc(cap * weights_by_model[k][c] / reference[c])
                for c in PERPS
            }
        chosen[k] = {"target": wanted, "capital": cap, "start_lots": old["lots"]}
    return chosen


def _previous(base, day):
    return (
        _read(base / (day - timedelta(days=1)).isoformat() / "ledger.json")["lanes"]
        if day > FIRST
        else {}
    )


def _reserve(old, model, order, books, funding_cash):
    """Precommit leg budgets. An unfilled reduction never finances another order."""
    lots = old["lots"]
    cash = {c: old["cash_by_asset"][c] + funding_cash.get(c, 0.0) for c in PERPS}
    equity, gross, _ = valuation(lots, cash, books)
    budget = (
        max(0.0, min(order["capital"], equity, STARTING_CASH) - gross)
        if equity is not None
        else 0
    )
    allocations = {}
    for c in PERPS:
        q = order["target"][c] - lots[c]
        trim = min(abs(q), abs(lots[c])) if lots[c] * q < 0 else 0
        grow = abs(q) - trim
        cap = STARTING_CASH if model == "btc" else STARTING_CASH / 4
        asks = levels(books.get(c), "asks")
        bids = levels(books.get(c), "bids")
        if grow and asks and bids and asks[0][0] >= bids[0][0]:
            # Reserve observed spread, modeled fees and transaction stress on both legs.
            price = asks[0][0]
            reserve = price + (price - bids[0][0]) + 2 * price * ALL_COSTS
            limit = max(0.0, cap - max(0, abs(lots[c]) - trim) * price)
            collateral = min(budget, limit, grow * reserve)
            budget -= collateral
        else:
            collateral = 0.0
        allocations[c] = {
            "target": order["target"][c],
            "reduce": trim,
            "budget": collateral,
        }
    return allocations


def _funding_cash(old, rates):
    return {
        c: -old["lots"][c] * sum(r * mark for _, r, mark in rates.get(c, []))
        for c in PERPS
    }


def settle(old, model, decision, books, tape, rates, at):
    """Price filled lots and reserve all capital committed to open risk."""
    lots = dict(old["lots"])
    cash = dict(old["cash_by_asset"])
    funding, fees, stress = 0.0, 0.0, 0.0
    fills = {}
    for c in PERPS:
        # Crypto funding ticks are outside the UTC 00:01 execution minute.
        for ts, rate, mark in rates.get(c, []):
            if at <= ts <= at + 66:
                raise ValueError(
                    "Funding overlaps execution; needs time-resolved attribution"
                )
            accrued = -lots[c] * rate * mark
            cash[c] += accrued
            funding += accrued

    order = decision["order"]
    target = order["target"]
    if old["lots"] != order["start_lots"]:
        raise ValueError("Precommitted inventory disagrees with the previous ledger")
    allocations = decision["allocations"]
    equity, pre_gross, _ = valuation(lots, cash, books)
    capital = max(0.0, min(STARTING_CASH, equity)) if equity is not None else 0.0
    for c in PERPS:
        book = books.get(c, {})
        if "received" not in book:
            continue
        allocation = allocations[c]
        decision_delta = target[c] - lots[c]
        q, px = execution(decision_delta, book, tape.get(c, []), at)
        if not q:
            continue
        # This is a dollar-capped simulated order. Only this leg's reserved funds
        # can accompany its witnessed quantity. Mark-to-exit and fees are covered.
        trim = min(allocation["reduce"], abs(q))
        sign = 1 if q > 0 else -1
        lo, hi = 0, abs(q) - trim
        after_trim = lots[c] + sign * trim
        ask = levels(book, "asks")[0][0]
        limit = STARTING_CASH if model == "btc" else STARTING_CASH / 4
        while lo < hi:
            mid = (lo + hi + 1) // 2
            add = sign * mid
            new = after_trim + add
            before_mark = liquidation_value(after_trim, book)
            after_mark = liquidation_value(new, book)
            if before_mark is None or after_mark is None:
                hi = mid - 1
                continue
            immediate_cost = max(
                0.0, add * px + mid * px * ALL_COSTS - after_mark + before_mark
            )
            reserved = mid * max(ask, px) + immediate_cost
            if (
                reserved <= allocation["budget"] + 1e-8
                and abs(new) * max(ask, px) <= limit + 1e-8
            ):
                lo = mid
            else:
                hi = mid - 1
        qty = sign * (trim + lo)
        if qty:
            value = abs(qty) * px
            fees += value * FEE
            stress += value * STRESS
            cash[c] -= qty * px + value * ALL_COSTS
            lots[c] += qty
            fills[c] = [qty, px]
    equity, gross, values = valuation(lots, cash, books)
    by_asset = {
        c: values[c] - old["value_by_asset"][c]
        if values[c] is not None and old["value_by_asset"][c] is not None
        else None
        for c in PERPS
    }
    return {
        "lots": lots,
        "target": target,
        "cash_by_asset": cash,
        "cash": STARTING_CASH + sum(cash.values()),
        "value_by_asset": values,
        "by_asset": by_asset,
        "equity": equity,
        "gross": gross,
        "funding": funding,
        "fees": fees,
        "stress_cost": stress,
        "fills": fills,
        "pnl": equity - old["equity"]
        if equity is not None and old["equity"] is not None
        else None,
        "cap_exceeded_before": pre_gross is not None and pre_gross > capital,
        "cap_exceeded_after": equity is not None and gross > min(STARTING_CASH, equity),
    }


def _days(first, last):
    for i in range((last - first).days + 1):
        yield first + timedelta(days=i)


def receipt(folder, name, produce):
    path = folder / (name + ".json")
    if path.exists():
        return _read(path)
    body = produce()
    save(path, body)
    return body


def _held(previous):
    return [
        c
        for c in PERPS
        if any(book["lots"][c] for lane in previous.values() for book in lane.values())
    ]


def _validate_rates(coin, left, right, rows):
    """Check (left, right] against the Eastern-time schedule, including either edge."""
    times = set()
    for ts, rate, mark in rows:
        if (
            not left < ts <= right
            or ts in times
            or not math.isfinite(rate)
            or abs(rate) > 0.02
            or not math.isfinite(mark)
            or mark <= 0
        ):
            raise ValueError("Invalid posted funding for " + coin)
        times.add(ts)
    if _missing_funding(left, right, "Crypto", times):
        raise ValueError("Missing scheduled crypto funding payment for " + coin)


def _validate_held(previous, left, right, rates):
    if set(rates) != set(_held(previous)):
        raise ValueError("Missing or unexpected assets in Perps funding receipt")
    for coin, rows in rates.items():
        _validate_rates(coin, left, right, rows)


def _rates(previous, at, through=None):
    left = at - DAY + 66
    right = min(at + 66, int(through)) if through is not None else at + 66

    def one(c):
        return c, daily_rates(c, left + 1, right)

    with ThreadPoolExecutor(4) as pool:
        rates = dict(pool.map(one, _held(previous)))
    _validate_held(previous, left, right, rates)
    return rates


def _capture(root, day, now):
    dest = root / "perps" / day.isoformat()
    at = arrival(day)
    dec = dest / "decision.json"
    prior_path = dest.parent / (day - timedelta(days=1)).isoformat() / "ledger.json"
    prior_ready = day == FIRST or prior_path.exists()
    if not dec.exists():
        if now >= at:
            save(
                dec,
                {
                    "recorded": now,
                    "arrival": at,
                    "status": "missed_decision",
                    "orders": {},
                },
            )
        elif not prior_ready:
            return
        else:
            error = dest / "input-status.json"
            if error.exists() and now - _read(error)["observed"] < 120:
                return
            try:
                prev = _previous(dest.parent, day)
                lanes = _lanes(day, prev)
                if not lanes:
                    return
                raw = (
                    {"recorded": time.time(), "arrival": at, "status": "liquidation"}
                    if day >= LIQUIDATE
                    else prepare(day, root)
                )
                raw["orders"] = {
                    lane: targets_before_arrival(
                        prev.get(lane, {}),
                        raw.get("weights"),
                        raw.get("reference"),
                        closing,
                    )
                    for lane, closing in lanes.items()
                }
                raw["recorded"] = time.time()
                if raw["recorded"] >= at:
                    raw = {
                        "recorded": raw["recorded"],
                        "arrival": at,
                        "status": "missed_decision",
                        "orders": {},
                    }
                save(dec, raw)
            except (
                requests.RequestException,
                RuntimeError,
                KeyError,
                OSError,
                ValueError,
            ) as exc:
                save(error, {"observed": time.time(), "message": str(exc)})
                return
    # By 23 UTC all regular crypto funding ticks for this UTC day have occurred.
    risk = dest / "risk-funding.json"
    if at - 3600 <= now < at - 90 and prior_ready and not risk.exists():
        previous = _previous(dest.parent, day)
        receipt(
            dest,
            "risk-funding",
            lambda: {"through": int(now), "rates": _rates(previous, at, now)},
        )
    if now < at:
        return
    if not (dest / "depth.json").exists():
        books = {}
        if now <= at + 5:

            def get_book(c):
                try:
                    _, b = depth(c)
                    if at <= b["requested"] <= b["received"] <= at + 5:
                        return c, b
                    return c, {"status": "late_depth"}
                except (
                    requests.RequestException,
                    RuntimeError,
                    KeyError,
                    OSError,
                    ValueError,
                ) as exc:
                    return c, {"status": type(exc).__name__}

            with ThreadPoolExecutor(len(PERPS)) as pool:
                books = dict(pool.map(get_book, PERPS))
        save(dest / "depth.json", books)
    if not (dest / "reservations.json").exists():
        captured = _read(dest / "depth.json")
        registered = _read(dec)
        previous = _previous(dest.parent, day) if prior_ready else {}
        risk_rates = {}
        if risk.exists():
            snapshot = _read(risk)
            if not at - 3600 <= snapshot["through"] < at:
                raise ValueError("Risk funding was not recorded before arrival")
            _validate_held(
                previous, at - DAY + 66, snapshot["through"], snapshot["rates"]
            )
            risk_rates = snapshot["rates"]
        res = {}
        if now <= at + 5 and registered["recorded"] < at:
            for lane, orders in registered["orders"].items():
                res[lane] = {}
                for k in MODELS:
                    old = previous.get(lane, {}).get(k, empty_book())
                    order = orders[k]
                    # If overnight funding is unverified, permit exits only.
                    if any(old["lots"].values()) and not risk.exists():
                        order = {**order, "capital": 0}
                    res[lane][k] = _reserve(
                        old, k, order, captured, _funding_cash(old, risk_rates)
                    )
        recorded = time.time()
        save(
            dest / "reservations.json",
            {"recorded": recorded, "lanes": res if recorded <= at + 5 else {}},
        )
    if now < at + 70 or (dest / "transactions.json").exists():
        return
    books = _read(dest / "depth.json")
    rows = (
        get_perps_pages("/trades", "trades", min_ts=at - 1, max_ts=at + 66)
        if any("received" in b for b in books.values())
        else []
    )
    save(dest / "transactions.json", transaction_support(rows, at))


def _apply_day(previous, day, dec, books, tape, rates, reservations):
    # Later prints only support an order already witnessed in the reservation receipt.
    tape = {
        c: [row for row in rows if row[0] >= reservations["recorded"]]
        for c, rows in tape.items()
    }
    out = {}
    for lane in _lanes(day, previous):
        old_lane = previous.get(lane, {})
        out[lane] = {}
        for k in MODELS:
            old = old_lane.get(k, empty_book())
            order = dec.get("orders", {}).get(lane, {}).get(k)
            allocations = reservations["lanes"].get(lane, {}).get(k)
            if order is None or allocations is None:
                order = {"target": old["lots"], "start_lots": old["lots"], "capital": 0}
                allocations = _reserve(old, k, order, {}, {})
            plan = {"order": order, "allocations": allocations}
            out[lane][k] = settle(old, k, plan, books, tape, rates, arrival(day))
    return out


def _lanes(day, previous):
    lanes = {}
    if (
        day < CONFIRM
        or "development" in previous
        and any(any(v["lots"].values()) for v in previous["development"].values())
    ):
        lanes["development"] = day >= CONFIRM
    if day >= CONFIRM and (
        day <= LIQUIDATE
        or "confirmation" in previous
        and any(any(v["lots"].values()) for v in previous["confirmation"].values())
    ):
        lanes["confirmation"] = day >= LIQUIDATE
    return lanes


def _process(root, day):
    dest = root / "perps" / day.isoformat()
    before = dest.parent / (day - timedelta(days=1)).isoformat() / "ledger.json"
    if not (dest / "transactions.json").exists() or (
        day > FIRST and not before.exists()
    ):
        return False
    prev = _read(before)["lanes"] if day > FIRST else {}
    lanes = _lanes(day, prev)
    if not lanes:
        return False
    at = arrival(day)
    dec, books, tape = [
        _read(dest / (n + ".json")) for n in ("decision", "depth", "transactions")
    ]

    rates = receipt(dest, "funding", lambda: _rates(prev, at))
    _validate_held(prev, at - DAY + 66, at + 66, rates)
    reservations = _read(dest / "reservations.json")
    out = _apply_day(prev, day, dec, books, tape, rates, reservations)
    timely = all("received" in books.get(c, {}) for c in PERPS)
    evidence = (
        "captured"
        if timely and reservations["lanes"] and dec.get("status") != "missed_decision"
        else "incomplete"
    )
    save(
        dest / "ledger.json",
        {
            "date": day.isoformat(),
            "arrival": at,
            "coverage": evidence,
            "depth_markets": sum("received" in b for b in books.values()),
            "decision_status": dec.get("status", "registered"),
            "lanes": out,
        },
    )
    return True


def _finished(base, day):
    path = base / day.isoformat() / "ledger.json"
    if day < LIQUIDATE or not path.exists():
        return False
    return all(
        not any(v["lots"].values())
        for lane in _read(path)["lanes"].values()
        for v in lane.values()
    )


def step(root, now=None):
    """Take any due action, then return. No sleeps; safe on repeated/concurrent calls."""
    now = time.time() if now is None else float(now)
    day = datetime.fromtimestamp(now, UTC).date()
    base = Path(root) / "perps"
    base.mkdir(parents=True, exist_ok=True)
    with (base / "worker.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"status": "busy"}
        previous = day - timedelta(days=1)
        if day > LIQUIDATE and any(_finished(base, d) for d in _days(LIQUIDATE, day)):
            return {"status": "flat"}
        # Protect the actual capture first; a delay repairing an earlier day cannot erase it.
        if day >= FIRST:
            _capture(Path(root), day, now)
        if (
            now > arrival(day) + 70
            and day + timedelta(days=1) >= FIRST
            and not _finished(base, day)
        ):
            _capture(Path(root), day + timedelta(days=1), now)
        for d in _days(FIRST, min(day, previous if now < arrival(day) + 70 else day)):
            if (base / d.isoformat() / "ledger.json").exists():
                continue
            _capture(Path(root), d, now)
            _process(Path(root), d)
            break
    return {"status": "observing"}


def replay(root, day):
    """Recalculate a committed ledger using only its original read-only receipts."""
    base = Path(root) / "perps"
    path = base / day.isoformat()
    ledger = _read(path / "ledger.json")
    oldpath = base / (day - timedelta(days=1)).isoformat() / "ledger.json"
    old = _read(oldpath)["lanes"] if day > FIRST else {}
    decision, books, trades, rates = [
        _read(path / (x + ".json"))
        for x in ("decision", "depth", "transactions", "funding")
    ]
    audit_decision(root, day)
    at = arrival(day)
    _validate_held(old, at - DAY + 66, at + 66, rates)
    reservations = _read(path / "reservations.json")
    if reservations["lanes"]:
        if not at <= reservations["recorded"] <= at + 5:
            raise ValueError("Perps reservation was not registered on time")
        risk_path = path / "risk-funding.json"
        risk = _read(risk_path) if risk_path.exists() else None
        if risk is not None:
            if not at - 3600 <= risk["through"] < at:
                raise ValueError("Invalid pre-arrival Perps funding clock")
            _validate_held(old, at - DAY + 66, risk["through"], risk["rates"])
        expected = {}
        for lane, orders in decision["orders"].items():
            expected[lane] = {}
            for model, order in orders.items():
                prior = old.get(lane, {}).get(model, empty_book())
                if risk is None and any(prior["lots"].values()):
                    order = {**order, "capital": 0}
                accrued = _funding_cash(prior, risk["rates"] if risk else {})
                expected[lane][model] = _reserve(prior, model, order, books, accrued)
        if expected != reservations["lanes"]:
            raise ValueError(
                "Perps risk reservation differs from the registered orders and depth"
            )
    calculated = _apply_day(old, day, decision, books, trades, rates, reservations)
    if calculated != ledger["lanes"]:
        raise ValueError("Perps ledger replay differs on " + day.isoformat())
    return True


def report(root):
    base = Path(root) / "perps"
    daily = []
    for path in sorted(base.glob("????-??-??/ledger.json")):
        record = _read(path)
        for lane, models in record["lanes"].items():
            daily.append(
                {
                    "date": record["date"],
                    "phase": lane,
                    "coverage": record["coverage"],
                    "models": models,
                }
            )
    return {
        "daily": daily,
        "models": list(MODELS),
        "starting_cash": STARTING_CASH,
        "target_gross": STARTING_CASH,
        "liquidated": any(
            _finished(base, date.fromisoformat(row["date"]))
            for row in daily
            if row["date"] >= LIQUIDATE.isoformat()
        ),
    }


def _historical_unwind(previous, since, ticks, posted):
    """Walk subsequent transactions once per independent model, in time order."""
    evidence = []
    for model, old in previous.items():
        cash, lots = dict(old["cash_by_asset"]), dict(old["lots"])
        fees = stress = funding = 0.0
        fills = {}
        for c, q in old["lots"].items():
            if not q:
                continue
            side = "ask" if q > 0 else "bid"
            stream = ticks[c][ticks[c]["side"] == side]
            last = since
            for tr in stream.itertuples():
                events = posted[c]
                events = events[(events.ts > last) & (events.ts <= tr.ts)]
                _validate_rates(
                    c, last, tr.ts, events[["ts", "rate", "mark"]].values.tolist()
                )
                funded = -lots[c] * float((events.rate * events.mark).sum())
                funding += funded
                last = tr.ts
                delta = -int(math.copysign(min(abs(lots[c]), int(tr.lots)), lots[c]))
                amount = abs(delta) * tr.px
                fees += amount * FEE
                stress += amount * STRESS
                cash[c] += funded - delta * tr.px - amount * ALL_COSTS
                lots[c] += delta
                evidence.append(
                    {
                        "model": model,
                        "coin": c,
                        "ts": tr.ts,
                        "lots": delta,
                        "price": tr.px,
                        "funding": funded,
                    }
                )
                fills[c] = [fills.get(c, [0])[0] + delta, tr.px]
                if not lots[c]:
                    break
        if any(lots.values()):
            raise ValueError(
                f"Residual {model} historical lots after subsequent transaction evidence: {lots}"
            )
        equity = STARTING_CASH + sum(cash.values())
        previous[model] = {
            **old,
            "cash_by_asset": cash,
            "cash": equity,
            "value_by_asset": cash,
            "equity": equity,
            "by_asset": {c: cash[c] - old["value_by_asset"][c] for c in PERPS},
            "lots": lots,
            "gross": 0.0,
            "funding": funding,
            "fees": fees,
            "stress_cost": stress,
            "pnl": equity - old["equity"],
            "fills": fills,
            "cap_exceeded_before": False,
            "cap_exceeded_after": False,
        }
    return evidence


def historical(root):
    """Separate November diagnostic using original quote bars and actual directional prints."""
    start, end = date(2026, 11, 1), date(2026, 11, 26)
    close, iv = historical_inputs()
    idx = np.arange(stamp("2026-06-01"), stamp(end.isoformat()) + DAY, DAY)
    closes = close.reindex(idx)
    targets = signal_weights(closes, iv.reindex(idx))
    units = pd.Series(contract_sizes())
    archive = _verified(
        "semester_perps_history.json.gz",
        "a4d03873df42b687f5d14130ebd5a5c23c2f4c85313116e8d683b9ae9d4fa5b6",
    )
    bars = pd.DataFrame(archive["bars"], columns=archive["bar_columns"])
    funding = {
        c: pd.DataFrame(rows, columns=["ts", "rate", "mark"])
        for c, rows in archive["funding"].items()
    }
    ticks = {
        c: pd.DataFrame(rows, columns=["ts", "side", "lots", "px"]).sort_values("ts")
        for c, rows in archive["unwind"].items()
    }
    previous = {k: empty_book() for k in MODELS}
    history = []
    clocks = [arrival(d) for d in _days(start, end)] + [
        stamp(end.isoformat()) + DAY - 60
    ]
    for i, at in enumerate(clocks):
        closing = i == len(clocks) - 1
        t = at // DAY * DAY
        decision = {
            "reference": closes.loc[t - 2 * DAY].mul(units).to_dict(),
            "weights": {k: w.loc[t].to_dict() for k, w in targets.items()},
        }
        rows = bars[bars.ts == at]
        books, trades = {}, {}
        for row in rows.itertuples():
            if not (
                np.isfinite(row.quoted_bid) and 0 < row.quoted_bid <= row.quoted_ask
            ):
                continue
            books[row.coin] = {
                "requested": at,
                "received": at,
                "bids": [[row.quoted_bid, 10**8]],
                "asks": [[row.quoted_ask, 10**8]],
            }
            trades[row.coin] = [
                [at + 1, side, float(px), int(q)]
                for side, px, q in (
                    ("bid", row.ask, row.ask_lots),
                    ("ask", row.bid, row.bid_lots),
                )
                if q >= 1 and np.isfinite(px) and px > 0
            ]
        prev = clocks[i - 1] if i else at - DAY
        rates = {}
        for c in PERPS:
            g = funding[c]
            r = g[g.ts.between(prev + 67, at + 66)]
            rates[c] = r[["ts", "rate", "mark"]].values.tolist()
            if i and any(v["lots"][c] for v in previous.values()):
                _validate_rates(c, prev + 66, at + 66, rates[c])
        prefrozen = targets_before_arrival(
            previous, decision["weights"], decision["reference"], closing
        )
        next_books = {}
        for k, v in previous.items():
            allocations = _reserve(v, k, prefrozen[k], books, _funding_cash(v, rates))
            next_books[k] = settle(
                v,
                k,
                {"order": prefrozen[k], "allocations": allocations},
                books,
                trades,
                rates,
                at,
            )
        previous = next_books
        history.append({"arrival": at, "liquidation": closing, "models": previous})
    previous = dict(previous)
    late = _historical_unwind(previous, clocks[-1] + 60, ticks, funding)
    history.append(
        {"arrival": stamp("2026-11-27"), "liquidation": True, "models": previous}
    )
    first_half = history[12]["models"]
    summary = {}
    for model, v in previous.items():
        summary[model] = {
            "marked_stressed_pnl": v["equity"] - STARTING_CASH
            if v["equity"] is not None
            else None,
            "first_half": first_half[model]["equity"] - STARTING_CASH
            if first_half[model]["equity"] is not None
            else None,
            "residual": {c: q for c, q in v["lots"].items() if q},
            "fills": sum(len(r["models"][model]["fills"]) for r in history),
            "fees": sum(r["models"][model]["fees"] for r in history),
            "stress_cost": sum(r["models"][model]["stress_cost"] for r in history),
            "funding": sum(r["models"][model]["funding"] for r in history),
        }
    out = {
        "kind": "historical_quote_and_print_proxy",
        "first": start.isoformat(),
        "last": end.isoformat(),
        "assumptions": "Prior two-day-lagged targets. Size at executable quotes is unknown; arrival-minute public same-direction prints cap fills and their adverse price includes the quote extreme. Marks use executable-side displayed price with unverified size. Residual lots are disclosed.",
        "models": summary,
        "daily": history,
    }

    with zipfile.ZipFile(
        Path(__file__).with_name("signal_universe_evidence.zip")
    ) as old:
        with old.open("perps-paper-clock-risk_trend+iv.csv") as f:
            original_sum = float(pd.read_csv(f).pnl.sum())
        published = json.loads(old.read("paper-clock-results.json"))["risk_trend+iv"][
            "stress"
        ]
    if abs(original_sum - published) > 1e-7:
        raise ValueError(
            "Legacy November daily ledger does not reconcile to the frozen result"
        )
    daily_primary = [r["models"]["primary"]["pnl"] for r in history[:-3]]
    # November 26 includes its regular allocation, end-of-day close and supported residual exits.
    daily_primary.append(sum(r["models"]["primary"]["pnl"] for r in history[-3:]))
    primary, hedge = summary["primary"], summary["btc"]
    out.update(
        legacy_daily_sum=original_sum,
        primary_minus_btc=primary["marked_stressed_pnl"] - hedge["marked_stressed_pnl"],
        best_day=max(daily_primary),
        ex_best_day=sum(daily_primary) - max(daily_primary),
        best_seven_days=max(
            sum(daily_primary[i : i + 7]) for i in range(len(daily_primary) - 6)
        ),
        by_asset=previous["primary"]["value_by_asset"],
        closing_fills=late,
    )
    save(Path(root) / "perps" / "historical-november.json", out)
    return summary
