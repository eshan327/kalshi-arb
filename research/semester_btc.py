"""BTC 15-minute challenger. Research and paper fills only."""

import argparse
import csv
import hashlib
import json
import math
import time
import zipfile
from datetime import UTC, datetime
from pathlib import Path

from semester_btc_data import epoch, historical_panel, persist

FIT_END = epoch("2026-11-20")
STUDY_END = epoch("2026-11-23")
FIRST = epoch("2026-12-02")
CONFIRM = epoch("2026-12-30")
END = epoch("2027-02-24")
BOOKS = ("baseline", "challenger")
PROTOCOL = "btc-5m-cf-market-pmchange30-v1"
HURDLE = 0.0
STRESS = 0.01


def day(ts):
    return datetime.fromtimestamp(ts, UTC).date().isoformat()


def logit(x):
    x = min(0.995, max(0.005, x))
    return math.log(x / (1 - x))


def sigmoid(x):
    return 1 / (1 + math.exp(-max(-80.0, min(80.0, x))))


def features(r):
    if (
        not r["book"]
        or r["cf"] is None
        or not r["pm"]
        or not r["pm"]["book"]
        or not r.get("prior_pm")
        or not r["prior_pm"]["book"]
    ):
        return None
    mid = sum(r["book"]) / 2
    external = sum(r["pm"]["book"]) / 2
    base = logit(mid)
    return base, [
        1.0,
        logit(r["cf"]) - base,
        logit(external) - logit(sum(r["prior_pm"]["book"]) / 2),
    ]


def fit(rows, width):
    import numpy as np

    pairs = [(features(x), x["outcome"]) for x in rows if features(x)]
    if len(pairs) < 20 or len({y for _, y in pairs}) < 2:
        raise ValueError("Insufficient matched training data")
    offsets = np.array([p[0] for p, y in pairs])
    x = np.array([p[1][:width] for p, y in pairs])
    y = np.array([y for p, y in pairs])
    coef = np.zeros(width)
    penalty = np.eye(width) * 10.0
    for _ in range(30):
        p = 1 / (1 + np.exp(-np.clip(offsets + x @ coef, -80, 80)))
        gradient = x.T @ (p - y) + penalty @ coef
        delta = np.linalg.solve((x.T * (p * (1 - p))) @ x + penalty, gradient)
        coef -= delta
        if max(abs(delta)) < 1e-10:
            break
    return coef.tolist()


def probability(row, coeffs):
    offset, v = features(row)
    return sigmoid(offset + sum(a * b for a, b in zip(coeffs, v)))


def fee(price):
    from decimal import ROUND_CEILING, Decimal

    p = Decimal(str(round(price, 8)))
    return float(
        (Decimal(".07") * p * (1 - p)).quantize(
            Decimal(".0001"), rounding=ROUND_CEILING
        )
    )


def signal(row, coeffs):
    p = probability(row, coeffs)
    b, a = row["book"]
    prices = (a, 1 - b)
    edges = [v - px - fee(px) - STRESS for v, px in zip((p, 1 - p), prices)]
    k = int(edges[1] > edges[0])
    return {
        "prob": p,
        "side": ("yes", "no")[k],
        "cap": prices[k],
        "edge": edges[k],
        "trade": edges[k] > HURDLE,
    }


def score_order(s, arrival, prints):
    if not s["trade"]:
        return "abstain", None
    if not arrival:
        return "missing_arrival", None
    side = s["side"]
    offer = arrival[1] if side == "yes" else 1 - arrival[0]
    if offer > s["cap"] + 1e-9:
        return "limit_miss", None
    price = next(
        (row[3] if side == "yes" else 1 - row[3] for row in prints if row[2] == side),
        None,
    )
    if price is None or max(offer, price) > s["cap"] + 1e-9:
        return "print_miss", None
    return "fill", max(offer, price)


def result_cash(outcome, side, price):
    payout = float(outcome) if side == "yes" else 1.0 - float(outcome)
    return round(payout - price - fee(price) - STRESS, 8)


def replay_bundle():
    archive = Path(__file__).with_name("semester_btc_replay.zip")
    if (
        hashlib.sha256(archive.read_bytes()).hexdigest()
        != "5a0539d0eadf1cd9dbd1a1464261477c3214e92b1bad3bb0f6c5094830009384"
    ):
        raise ValueError("BTC replay archive checksum mismatch")
    with zipfile.ZipFile(archive) as z:
        return json.loads(z.read("panel.json")), json.loads(z.read("prints.json"))


def research(root, panel, force=False, refresh=False):

    if (
        (root / "model.json").exists()
        and not force
        and not refresh
        and (root / "historical.json").exists()
    ):
        saved = json.loads((root / "historical.json").read_text())
        digest = hashlib.sha256((root / "model.json").read_bytes()).hexdigest()
        if digest != saved["model_sha256"]:
            raise ValueError("Cached model differs from historical report")
        ledger = root / "trades.csv"
        if ledger.is_file() and hashlib.sha256(
            ledger.read_bytes()
        ).hexdigest() == saved.get("ledger_sha256"):
            return saved
        # Restore missing or truncated research ledgers from the frozen inputs.
    frozen_prints = None
    if refresh:
        rows = historical_panel(root, panel)
    else:
        rows, frozen_prints = replay_bundle()
    persist(root / "panel-30s.json", rows)
    train = [
        r
        for r in rows
        if epoch("2026-11-16") <= r["decision"] < FIT_END
        and r["settled"] is not None
        and r["settled"] < FIT_END
    ]
    test = [r for r in rows if FIT_END <= r["decision"] < STUDY_END]
    model = {
        "protocol": PROTOCOL,
        "fit_before": FIT_END,
        "coefficients": dict(zip(BOOKS, (fit(train, 2), fit(train, 3)), strict=True)),
        "panel_sha256": hashlib.sha256(
            (root / "panel-30s.json").read_bytes()
        ).hexdigest(),
        "pm_max_age_seconds": 5,
        "external_change_seconds": 30,
        "reference_lag_seconds": 2,
        "decision_seconds_before_close": 300,
        "hurdle_dollars": HURDLE,
        "stress_dollars": STRESS,
        "train_matched": sum(bool(features(r)) for r in train),
    }
    # Linear algebra backends can differ at the last floating-point bit. Verify
    # the fit, then use the published coefficient representation for immutable receipts.
    canonical = json.loads(
        Path(__file__).with_name("semester_btc_model.json").read_text()
    )
    if model["panel_sha256"] == canonical["panel_sha256"]:
        for name in BOOKS:
            if not all(
                math.isclose(actual, expected, abs_tol=1e-11, rel_tol=1e-11)
                for actual, expected in zip(
                    model["coefficients"][name],
                    canonical["coefficients"][name],
                    strict=True,
                )
            ):
                raise ValueError(
                    "Reproduced fit disagrees with frozen BTC coefficients"
                )
        model["coefficients"] = canonical["coefficients"]
    path = root / "model.json"
    if path.exists() and json.loads(path.read_text()) != model:
        raise ValueError("Frozen BTC model differs; use a new study directory")
    if not path.exists():
        persist(path, model)
    if time.time() < CONFIRM and not (root / "freeze.sha256").exists():
        (root / "freeze.sha256").write_text(
            hashlib.sha256(path.read_bytes()).hexdigest() + "\n"
        )
    ledgers = []
    tape = None
    counts = {
        "covered_official_contracts": len(test),
        "matched_contracts": 0,
        "missing_pm": 0,
        "missing_prior_pm": 0,
        "missing_cf": 0,
        "missing_kalshi": 0,
    }
    for r in test:
        counts["missing_pm"] += int(not (r["pm"] and r["pm"]["book"]))
        counts["missing_prior_pm"] += int(not (r["prior_pm"] and r["prior_pm"]["book"]))
        counts["missing_cf"] += int(r["cf"] is None)
        counts["missing_kalshi"] += int(not r["book"])
        if not features(r):
            continue
        counts["matched_contracts"] += 1
        for name in BOOKS:
            s = signal(r, model["coefficients"][name])
            arrival = r["arrival"]
            prints = []
            if (
                s["trade"]
                and arrival
                and (arrival[1] if s["side"] == "yes" else 1 - arrival[0])
                <= s["cap"] + 1e-9
            ):
                start = r["decision"] + 60
                if frozen_prints is None:
                    from range_replication import TradeTape

                    if tape is None:
                        tape = TradeTape(root / "cache")
                    prints = tape.read(r["ticker"], start, start + 2)
                else:
                    prints = frozen_prints[f"{r['ticker']}/{start}-{start + 2}"]
            event, px = score_order(s, arrival, prints)
            y = r["outcome"]
            ledgers.append(
                {
                    "day": day(r["decision"]),
                    "ticker": r["ticker"],
                    "book": name,
                    "decision": r["decision"],
                    "outcome": y,
                    "mid": sum(r["book"]) / 2,
                    "cf": r["cf"],
                    **s,
                    "event": event,
                    "fill_price": px,
                    "pnl": result_cash(y, s["side"], px) if px is not None else 0.0,
                }
            )
    result = {
        "protocol": PROTOCOL,
        "train_before": day(FIT_END),
        "evaluation_end_exclusive": day(STUDY_END),
        "scheduled_test_contracts": 288,
        "covered_train_contracts": len(train),
        "train_matched": model["train_matched"],
        "test_coverage": counts,
        "execution": "Historical one-minute delayed capped offer and a same-side whole-lot print within two seconds; scheduled fee plus $0.01 per fill.",
        "model_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "books": {},
    }
    for name in BOOKS:
        vals = [r for r in ledgers if r["book"] == name]
        daily = {day(FIT_END + i * 86400): 0.0 for i in range(3)}
        for r in vals:
            daily[r["day"]] += r["pnl"]
        scores = {
            key: sum((r[key] - r["outcome"]) ** 2 for r in vals) / len(vals)
            if vals
            else None
            for key in ("prob", "mid", "cf")
        }
        result["books"][name] = {
            "eligible": len(vals),
            "orders": sum(r["trade"] for r in vals),
            "fills": sum(r["event"] == "fill" for r in vals),
            "daily": daily,
            "net": round(sum(daily.values()), 8),
            "brier": scores,
        }
    result["local_session"] = {}
    for name in BOOKS:
        vals = [
            r for r in ledgers if r["book"] == name and r["decision"] % 86400 < 7200
        ]
        result["local_session"][name] = {
            "eligible": len(vals),
            "orders": sum(r["trade"] for r in vals),
            "fills": sum(r["event"] == "fill" for r in vals),
            "net": round(sum(r["pnl"] for r in vals), 8),
        }
    result["paired_daily"] = {
        date: round(
            result["books"]["challenger"]["daily"][date]
            - result["books"]["baseline"]["daily"][date],
            8,
        )
        for date in result["books"]["baseline"]["daily"]
    }
    if ledgers:
        with (root / "trades.csv").open("w", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=list(ledgers[0]))
            writer.writeheader()
            writer.writerows(ledgers)
    if (root / "trades.csv").exists():
        result["ledger_sha256"] = hashlib.sha256(
            (root / "trades.csv").read_bytes()
        ).hexdigest()
    persist(root / "historical.json", result)
    return result


def status(root, now=None):
    from semester_btc_paper import status as paper_status

    return paper_status(Path(root), time.time() if now is None else now)


def verify(root):
    from semester_btc_paper import verify as verify_paper

    root = Path(root)
    verdict = verify_paper(root)
    saved = root / "historical.json"
    if saved.exists():
        history = json.loads(saved.read_text())
        ledger = root / "trades.csv"
        if not ledger.is_file() or hashlib.sha256(
            ledger.read_bytes()
        ).hexdigest() != history.get("ledger_sha256"):
            verdict["errors"].append("Historical BTC trade ledger checksum mismatch")
        if history.get("model_sha256") != verdict["model_sha256"]:
            verdict["errors"].append("Historical BTC model checksum mismatch")
        baseline = json.loads(
            Path(__file__).with_name("semester_btc_results.json").read_text()
        )["historical"]
        if (
            history.get("model_sha256") == baseline["model_sha256"]
            and history != baseline
        ):
            verdict["errors"].append(
                "Historical BTC report differs from the pinned result"
            )
    verdict["ok"] = not verdict["errors"]
    return verdict


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("command", choices=("research", "paper", "status", "verify"))
    p.add_argument("--root", type=Path, default=Path("output/semester/btc"))
    p.add_argument("--panel", type=Path, default=Path("output/panel"))
    p.add_argument(
        "--refresh",
        action="store_true",
        help="Rebuild historical inputs from source archives and the existing Kalshi panel cache",
    )
    a = p.parse_args()
    if a.command == "research":
        result = research(a.root, a.panel, refresh=a.refresh)
    elif a.command == "paper":
        from semester_btc_paper import run

        run(a.root)
        result = status(a.root)
    elif a.command == "verify":
        result = verify(a.root)
    else:
        result = status(a.root)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
