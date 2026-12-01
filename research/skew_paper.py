"""Exploratory W28 skew-breadth paper accounts on Kalshi BTC, public market data only."""

import argparse
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import json
import math
from pathlib import Path
import time

import numpy as np
import semester_perps as s
from signal_grid.paper import daily_rates, save
from data.kalshi_perps import get_perps_pages
from core.config import KALSHI_ENV, PERPS_API_BASE_URL
import requests

NAMES = ("w28", "magnitude_long", "btc_only", "cash")
REGISTRATION = {
    "name": "Exploratory 28-day realized-skew breadth on BTC",
    "first": s.FIRST.isoformat(),
    "liquidate": s.LIQUIDATE.isoformat(),
    "clock_utc": "00:01",
    "accounts": list(NAMES),
    "starting_usd": 1000,
    "coins": list(s.PERPS),
    "execution_ticker": "KXBTCPERP",
    "units_per_lot": 0.0001,
    "signal": "Mean of the signs of the third centered moment in 28 daily log returns across eight originally listed crypto assets, using complete closes through UTC D-2. Controls use absolute breadth, BTC's own skew sign, and cash.",
    "cost_each_fill": {"assumed_taker": s.FEE, "extra": s.STRESS},
    "rule": "Independent whole-lot BTC accounts, gross capped at the lower of equity or USD 1000 per new order, original targets recorded before the clock, reservations within five seconds, only later directional public prints and observed depth. Charge all actual held ET funding; miss late entries, retry unfilled terminal liquidation daily until flat.",
    "interpretation": "Exploratory prospective collection after a retrospective 184-rule search. All four accounts start flat. No routed orders.",
}
DAY = 86400


def read(path):
    return json.loads(path.read_text())


def live():
    if KALSHI_ENV != "prod" or "demo" in PERPS_API_BASE_URL:
        raise ValueError(
            "Skew paper fallback data requires the production Kalshi public-data configuration"
        )


def freeze(path, value):
    if path.exists():
        if read(path) != value:
            raise ValueError(f"Existing receipt differs: {path}")
    else:
        save(path, value)


# Sources directly responsible for the signal, clocks, funding, fills, and public data reads.
CODE_FILES = (
    "research/skew_paper.py",
    "research/semester_perps.py",
    "research/semester_calendar.py",
    "research/signal_grid/paper.py",
    "research/signal_grid/perps.py",
    "research/signal_grid/data.py",
    "research/momentum_depth.py",
    "research/panel_data.py",
    "src/perps_backtest.py",
    "src/data/kalshi_perps.py",
    "src/data/kalshi_rest.py",
    "src/core/config.py",
    "research/panel-requirements.txt",
    "uv.lock",
)


def code_hashes():
    root = Path(__file__).resolve().parents[1]
    return {
        name: hashlib.sha256((root / name).read_bytes()).hexdigest()
        for name in CODE_FILES
    }


LOADED_CODE = code_hashes()


def check_code(base, *, first_step=None):
    path = base / "code-receipt.json"
    hashes = code_hashes()
    if hashes != LOADED_CODE:
        raise ValueError("Skew execution source changed since startup")
    if not path.exists() and first_step is not None:
        freeze(path, {"recorded": first_step, "sha256": hashes})
    receipt = read(path)
    if receipt["sha256"] != hashes or not math.isfinite(receipt["recorded"]):
        raise ValueError("Skew execution code receipt differs")


def initial():
    return {name: s.empty_book() for name in NAMES}


def weights(rows, day):
    asof = s.arrival(day) - 60 - 2 * DAY
    times = [r["day"] for r in rows]
    if len(times) < 29 or times[-29:] != list(range(asof - 28 * DAY, asof + DAY, DAY)):
        raise ValueError(
            "Skew inputs need 29 consecutive completed UTC closes through D-2"
        )
    px = np.asarray([[r[c] for c in s.PERPS] for r in rows[-29:]], dtype=float)
    if not np.isfinite(px).all() or (px <= 0).any():
        raise ValueError("Invalid crypto close")
    returns = np.diff(np.log(px), axis=0)
    centr = returns - returns.mean(axis=0)
    sign = np.sign(np.mean(centr**3, axis=0))
    signal = float(np.mean(sign))
    btc = float(sign[s.PERPS.index("BTC")])
    return {
        "w28": signal,
        "magnitude_long": abs(signal),
        "btc_only": btc,
        "cash": 0.0,
    }, float(px[-1, s.PERPS.index("BTC")]) * REGISTRATION["units_per_lot"]


def orders(old, w, ref, closing=False):
    out = {}
    for name, b in old.items():
        cap = max(0.0, min(1000.0, b["equity"])) if b["equity"] is not None else 0.0
        lots = dict.fromkeys(s.PERPS, 0)
        lots["BTC"] = (
            0
            if closing
            else (
                int(cap * w[name] / ref)
                if b["equity"] is not None
                else b["lots"]["BTC"]
            )
        )
        out[name] = {"start_lots": b["lots"], "target": lots, "capital": cap}
    return out


def decision(root, day, old, observed):
    d = root / "skew" / day.isoformat()
    at = s.arrival(day)
    if observed >= at:
        return {"arrival": at, "recorded": observed, "status": "missed", "orders": {}}
    if day >= s.LIQUIDATE:
        return {
            "arrival": at,
            "recorded": observed,
            "status": "liquidation",
            "orders": orders(old, None, None, True),
        }
    upstream = root / "perps" / day.isoformat() / "decision.json"
    if not upstream.exists():
        return None
    record = read(upstream)
    h = record.get("inputs_sha256", "")
    if record.get("status") == "missed_decision":
        return None
    if (
        record["arrival"] != at
        or record["as_of"] != at - 60 - 2 * DAY
        or not record["recorded"] <= observed
        or record["recorded"] >= at
        or len(h) != 64
        or any(c not in "0123456789abcdef" for c in h)
    ):
        raise ValueError("Invalid upstream close-input receipt")
    rows = read(root / "perps" / "inputs" / (h + ".json"))
    if s._input_hash(rows) != h:
        raise ValueError("Input SHA256 differs")
    w, ref = weights(rows, day)
    freeze(d.parent / "inputs" / (h + ".json"), rows)
    return {
        "arrival": at,
        "recorded": observed,
        "status": "registered",
        "inputs_sha256": h,
        "upstream_recorded": record["recorded"],
        "weights": w,
        "reference": ref,
        "orders": orders(old, w, ref),
    }


def btc_rates(old, left, right, source):
    if not any(b["lots"]["BTC"] for b in old.values()):
        return {}
    if source and "BTC" in source:
        rows = [v for v in source["BTC"] if left < v[0] <= right]
        try:
            s._validate_rates("BTC", left, right, rows)
        except ValueError:
            pass  # Retry the official BTC-only history when the shared query is incomplete.
        else:
            return {"BTC": rows}
    live()
    rows = daily_rates("BTC", int(left) + 1, int(right))
    s._validate_rates("BTC", left, right, rows)
    return {"BTC": rows}


def validate_rates(old, left, right, rates):
    held = any(b["lots"]["BTC"] for b in old.values())
    if set(rates) != ({"BTC"} if held else set()):
        raise ValueError("Funding receipt does not match held assets")
    if held:
        s._validate_rates("BTC", left, right, rates["BTC"])


def allocations(old, dec, book, risk):
    if not dec["orders"]:
        return {}
    return {
        name: s._reserve(
            b,
            "btc",
            {**dec["orders"][name], "capital": 0.0}
            if b["lots"]["BTC"] and risk is None
            else dec["orders"][name],
            book,
            s._funding_cash(b, risk["rates"] if risk else {}),
        )
        for name, b in old.items()
    }


def settle(old, dec, books, res, tape, rates):
    out = {}
    at = dec["arrival"]
    support = {"BTC": [p for p in tape.get("BTC", []) if p[0] >= res["recorded"]]}
    for name, b in old.items():
        order = dec["orders"].get(name)
        alloc = res["allocations"].get(name)
        if order is None or alloc is None:
            order = {"start_lots": b["lots"], "target": b["lots"], "capital": 0.0}
            alloc = s._reserve(b, "btc", order, {}, {})
        out[name] = s.settle(
            b, "btc", {"order": order, "allocations": alloc}, books, support, rates, at
        )
    return out


def get_book(shared, at, now):
    if (shared / "depth.json").exists():
        row = read(shared / "depth.json").get("BTC", {})
    elif now > at + 5:
        return {}
    else:
        live()
        _, row = s.depth("BTC")
    if not (at <= row.get("requested", 0) <= row.get("received", 0) <= at + 5):
        return {}
    return {"BTC": row}


def check_decision(base, day, old, reg):
    at = s.arrival(day)
    when = reg["recorded"]
    if not math.isfinite(when) or reg["arrival"] != at:
        raise ValueError("Invalid skew arrival")
    if reg["status"] == "missed":
        if reg["orders"] or when < at:
            raise ValueError("Invalid missed clock")
        return
    if when >= at:
        raise ValueError("Late registered skew decision")
    if day >= s.LIQUIDATE:
        wanted = orders(old, None, None, True)
        if reg["status"] != "liquidation":
            raise ValueError("Missing forced liquidation")
    else:
        h = reg["inputs_sha256"]
        if len(h) != 64 or any(c not in "0123456789abcdef" for c in h):
            raise ValueError("Invalid source digest")
        rows = read(base / "inputs" / (h + ".json"))
        if s._input_hash(rows) != h:
            raise ValueError("Source close digest differs")
        w, ref = weights(rows, day)
        if (
            reg["status"] != "registered"
            or reg["upstream_recorded"] > when
            or reg["weights"] != w
            or reg["reference"] != ref
        ):
            raise ValueError("Source does not reproduce decision")
        wanted = orders(old, w, ref)
    if wanted != reg["orders"]:
        raise ValueError("Skew targets differ")


def process(root, day, old, clock):
    at = s.arrival(day)
    base = root / "skew"
    dest = base / day.isoformat()
    shared = root / "perps" / day.isoformat()
    path = dest / "decision.json"
    now = clock()
    if not path.exists():
        dec = decision(root, day, old, now)
        if dec is None:
            return False
        actual = clock()
        if actual >= at and dec["status"] != "missed":
            dec = {"recorded": actual, "arrival": at, "status": "missed", "orders": {}}
        else:
            dec["recorded"] = actual
        freeze(path, dec)
    dec = read(path)
    risk_path = dest / "risk-funding.json"
    left = at - DAY + 66
    if at - 3600 <= now < at - 90 and not risk_path.exists():
        got = (
            read(shared / "risk-funding.json")
            if (shared / "risk-funding.json").exists()
            else {}
        )
        through = int(now)
        if got and at - 3600 <= got["through"] <= now:
            through = got["through"]
        else:
            got = {}
        rates = btc_rates(old, left, through, got.get("rates"))
        when = clock()
        if when < at:
            freeze(risk_path, {"through": through, "recorded": when, "rates": rates})
    if now < at:
        return False
    risk = read(risk_path) if risk_path.exists() else None
    depth_path = dest / "depth.json"
    if not depth_path.exists():
        freeze(depth_path, get_book(shared, at, clock()))
    books = read(depth_path)
    reservation = dest / "reservation.json"
    if not reservation.exists():
        available = (
            allocations(old, dec, books, risk) if books and clock() <= at + 5 else {}
        )
        observed = clock()
        freeze(
            reservation,
            {
                "recorded": observed,
                "allocations": available if observed <= at + 5 else {},
            },
        )
    if now < at + 70:
        return False
    tape_path = dest / "transactions.json"
    if not tape_path.exists():
        tape = {}
        if books:
            if (shared / "transactions.json").exists():
                tape = read(shared / "transactions.json")
            else:
                live()
                tape = s.transaction_support(
                    get_perps_pages(
                        "/trades",
                        "trades",
                        ticker="KXBTCPERP",
                        is_block_trade="false",
                        min_ts=at - 1,
                        max_ts=at + 66,
                    ),
                    at,
                )
        freeze(tape_path, {"BTC": tape.get("BTC", [])})
    funding_path = dest / "funding.json"
    if not funding_path.exists():
        source = (
            read(shared / "funding.json")
            if (shared / "funding.json").exists()
            else None
        )
        freeze(funding_path, btc_rates(old, left, at + 66, source))
    rates = read(funding_path)
    validate_rates(old, left, at + 66, rates)
    res = read(reservation)
    models = settle(old, dec, books, res, read(tape_path), rates)
    coverage = (
        "captured"
        if books and res["allocations"] and dec["status"] != "missed"
        else "missed"
    )
    freeze(
        dest / "ledger.json", {"arrival": at, "coverage": coverage, "accounts": models}
    )
    return True


def finished(day, old):
    return day >= s.LIQUIDATE and all(not b["lots"]["BTC"] for b in old.values())


def step(root, now=None):
    root = Path(root)
    base = root / "skew"
    base.mkdir(parents=True, exist_ok=True)
    clock = time.time if now is None else lambda: float(now)
    wall = clock()
    with (base / "worker.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        freeze(base / "registration.json", REGISTRATION)
        check_code(base, first_step=wall)
        day = s.FIRST
        old = initial()
        journals = sorted(base.glob("????-??-??/ledger.json"))
        if journals:
            latest = journals[-1]
            day = datetime.fromisoformat(latest.parent.name).date()
            old = read(latest)["accounts"]
            if finished(day, old):
                return
            day += timedelta(days=1)
        # Catch up chronologically; missing quote clocks are permanent misses.
        while s.arrival(day) <= wall + DAY:
            journal = base / day.isoformat() / "ledger.json"
            if journal.exists():
                old = read(journal)["accounts"]
            elif process(root, day, old, clock):
                old = read(journal)["accounts"]
            else:
                return
            if finished(day, old):
                return
            day += timedelta(days=1)


def verify(root):
    base = Path(root) / "skew"
    check_code(base)
    if read(base / "registration.json") != REGISTRATION:
        raise ValueError("Skew registration differs")
    old = initial()
    day = s.FIRST
    decisions = closed = 0
    for folder in sorted(base.glob("????-??-??")):
        if folder.name != day.isoformat():
            raise ValueError("Skew receipt chronology has a gap")
        path = folder / "decision.json"
        if not path.exists():
            break
        reg = read(path)
        check_decision(base, day, old, reg)
        decisions += 1
        at = s.arrival(day)
        left = at - DAY + 66
        risk = (
            read(folder / "risk-funding.json")
            if (folder / "risk-funding.json").exists()
            else None
        )
        if risk:
            if not at - 3600 <= risk["through"] <= risk["recorded"] < at:
                raise ValueError("Invalid prior funding cutoff")
            validate_rates(old, left, risk["through"], risk["rates"])
        rp = folder / "reservation.json"
        if rp.exists():
            books = read(folder / "depth.json")
            res = read(rp)
            if books and (
                set(books) != {"BTC"}
                or not at
                <= books["BTC"]["requested"]
                <= books["BTC"]["received"]
                <= at + 5
            ):
                raise ValueError("Invalid BTC depth timing")
            if (
                not math.isfinite(res["recorded"])
                or res["recorded"] < at
                or (books and res["recorded"] < books["BTC"]["received"])
            ):
                raise ValueError("Reservation precedes depth")
            planned = (
                allocations(old, reg, books, risk)
                if books and res["recorded"] <= at + 5
                else {}
            )
            if planned != res["allocations"]:
                raise ValueError("Allocation differs")
        if not (folder / "ledger.json").exists():
            break
        tape = read(folder / "transactions.json")
        rates = read(folder / "funding.json")
        if set(tape) != {"BTC"} or any(
            not at <= t <= at + 66
            or side not in ("bid", "ask")
            or not math.isfinite(px)
            or px <= 0
            or int(n) != n
            or n <= 0
            for t, side, px, n in tape["BTC"]
        ):
            raise ValueError("Invalid BTC tape")
        validate_rates(old, left, at + 66, rates)
        actual = read(folder / "ledger.json")
        expected = settle(old, reg, books, res, tape, rates)
        coverage = (
            "captured"
            if books and res["allocations"] and reg["status"] != "missed"
            else "missed"
        )
        if actual != {"arrival": at, "coverage": coverage, "accounts": expected}:
            raise ValueError("Skew account replay differs")
        old = expected
        closed += 1
        if finished(day, old):
            break
        day += timedelta(days=1)
    return {"decisions_verified": decisions, "ledgers_verified": closed}


def status(root):
    base = Path(root) / "skew"
    ledgers = sorted(base.glob("*/ledger.json"))
    decisions = sorted(base.glob("*/decision.json"))
    latest = read(ledgers[-1]) if ledgers else None
    books = latest["accounts"] if latest else initial()
    return {
        "study": "exploratory W28",
        "registered": (base / "registration.json").exists(),
        "latest_decision": decisions[-1].parent.name if decisions else None,
        "latest_ledger": ledgers[-1].parent.name if ledgers else None,
        "missed_windows": sum(read(p)["coverage"] == "missed" for p in ledgers),
        "accounts": {
            k: {
                "btc_lots": v["lots"]["BTC"],
                "equity_usd": v["equity"],
                "pnl_usd": v["equity"] - 1000 if v["equity"] is not None else None,
            }
            for k, v in books.items()
        },
        "complete": bool(
            latest
            and finished(datetime.fromisoformat(ledgers[-1].parent.name).date(), books)
        ),
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=["paper", "status", "verify"])
    p.add_argument("--root", type=Path, default=Path("output/semester"))
    p.add_argument("--once", action="store_true")
    args = p.parse_args()
    if args.action != "paper":
        print(
            json.dumps(
                (status if args.action == "status" else verify)(args.root), indent=2
            )
        )
        return
    while True:
        try:
            step(args.root)
        except (requests.RequestException, RuntimeError, ValueError) as exc:
            if args.once:
                raise
            print(f"Skew paper retry: {exc}", flush=True)
            time.sleep(2)
            continue
        if args.once or (
            time.time() >= s.arrival(s.LIQUIDATE) and status(args.root)["complete"]
        ):
            break
        # The depth receipt and allocation must land within five seconds of the published clock.
        seconds = time.time() % DAY
        time.sleep(0.15 if 57 <= seconds <= 67 else 2.0)
    print(json.dumps(status(args.root), indent=2))


if __name__ == "__main__":
    main()
