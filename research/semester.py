"""Run the club's paper study and inspect its evidence. All times are UTC."""

import argparse
import fcntl
import hashlib
import json
import logging
import os
import signal
import subprocess
import sys
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from semester_calendar import CONFIRM, FIRST, LIQUIDATE, confirmation_dates
from semester_reporting import markdown, portfolio_stats
from semester_score import assess
from signal_grid.paper import save

REPO = Path(__file__).resolve().parents[1]
DEFAULT = Path("output/semester")
LEGACY = Path("output/signal-universe/paper")
LOG = logging.getLogger("semester")


def read(path, default=None):
    return json.loads(path.read_text()) if path.is_file() else default


def seed_btc(root):
    """Install the identical fitted artifact for portable paper-only checkouts."""
    from tempfile import NamedTemporaryFile

    fitted = REPO / "research/semester_btc_model.json"
    key = digest(fitted)
    base = root / "btc"
    base.mkdir(parents=True, exist_ok=True)
    for path, data in (
        (base / "model.json", fitted.read_bytes()),
        (base / "freeze.sha256", (key + "\n").encode()),
    ):
        if path.exists():
            continue
        # An existing operator model requires its original freeze receipt.
        if path.name == "freeze.sha256" and digest(base / "model.json") != key:
            continue
        with NamedTemporaryFile(dir=base, delete=False) as f:
            tmp = Path(f.name)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        try:
            try:
                os.link(tmp, path)
            except FileExistsError:
                pass
        finally:
            tmp.unlink(missing_ok=True)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def manifest(name, root):
    shared = [
        "research/semester.py",
        "research/semester_calendar.py",
        "research/semester_score.py",
        "uv.lock",
        "research/panel-requirements.txt",
        "src/core/config.py",
        "src/data/kalshi_rest.py",
        "src/data/kalshi_ws.py",
    ]
    if name == "perps":
        files = [
            "research/semester_perps.py",
            "research/signal_grid/paper.py",
            "research/signal_grid/perps.py",
            "research/signal_grid/ensembles.py",
            "research/signal_grid/data.py",
            "research/signal_grid/context.py",
            "research/momentum_depth.py",
            "src/data/kalshi_perps.py",
            "src/perps_backtest.py",
            "research/quarterly_carry.py",
            "research/perps_portability.py",
            "research/semester_perps_seed.json.gz",
        ]
    elif name == "btc":
        files = [
            str(p.relative_to(REPO))
            for p in sorted((REPO / "research").glob("semester_btc*.py"))
        ]
        files += [
            "src/pricing/asian_pricer.py",
            "src/pricing/baseline.py",
            "src/pricing/vol_estimator.py",
            "src/data/orderbook.py",
            "src/backtesting/cf.py",
            "research/range_replication.py",
        ]
    else:
        raise ValueError(name)
    hashes = {f: digest(REPO / f) for f in shared + files}
    if name == "btc":
        hashes["fitted BTC model"] = digest(root / "btc/model.json")
    return hashes


def registration(root, name, now, create=False):
    path = root / "registered" / (name + ".json")
    receipt = read(path)
    if name == "btc" and not (root / "btc/model.json").is_file():
        return {"status": "model unavailable", "verified": False}
    hashes = manifest(name, root)
    if not receipt and create and now.date() < date.fromisoformat(CONFIRM):
        receipt = {
            "book": name,
            "recorded_utc": now.isoformat(),
            "sha256": hashes,
            "first": FIRST,
            "confirmation": CONFIRM,
            "liquidation": LIQUIDATE,
            "benchmark": "BTC matched to pretrade exposure"
            if name == "perps"
            else "Kalshi-only forecast",
        }
        save(path, receipt)
    if not receipt:
        return {"status": "unregistered", "verified": False}
    valid = receipt["sha256"] == hashes and datetime.fromisoformat(
        receipt["recorded_utc"]
    ).date() < date.fromisoformat(CONFIRM)
    return {
        "status": "frozen" if valid else "version mismatch",
        "verified": valid,
        "receipt": str(path),
        "recorded_utc": receipt["recorded_utc"],
        "model_sha256": receipt["sha256"].get("fitted BTC model"),
    }


def add_known(a, b):
    return None if a is None or b is None else a + b


def perps_candidate(paper, verified):
    days = {}
    last = (date.fromisoformat(LIQUIDATE) - timedelta(days=1)).isoformat()
    for row in paper["daily"]:
        if row["phase"] != "confirmation":
            continue
        m = row["models"]
        if row["date"] >= LIQUIDATE:
            if last in days:
                days[last]["net"] = add_known(days[last]["net"], m["primary"]["pnl"])
                days[last]["benchmark"] = add_known(
                    days[last]["benchmark"], m["btc"]["pnl"]
                )
        else:
            days[row["date"]] = {
                "net": m["primary"]["pnl"],
                "benchmark": m["btc"]["pnl"],
                "observed": int(row["coverage"] == "captured"),
                "scheduled": 1,
            }
    return {
        "days": days,
        "verified": verified,
        "flat": paper["liquidated"],
        "expected": len(list(confirmation_dates())),
    }


def btc_candidate(paper, verified, now):
    days = {}
    primary = paper["books"]["challenger"]
    bench = paper["books"]["baseline"]
    for day in confirmation_dates():
        c = paper.get("coverage", {}).get(day)
        if not c or day >= now.date().isoformat():
            continue
        unresolved = c.get("pending", 0)
        days[day] = {
            "net": None if unresolved else primary["daily"].get(day),
            "benchmark": None if unresolved else bench["daily"].get(day),
            "observed": c["observed"],
            "scheduled": c["scheduled"],
        }
    flat = now.date().isoformat() >= LIQUIDATE and not (
        primary["pending"] or bench["pending"]
    )
    return {
        "days": days,
        "verified": verified,
        "flat": flat,
        "expected": 8 * len(list(confirmation_dates())),
    }


def audit_btc_versions(root, registration):
    expected = registration.get("model_sha256")
    for path in (root / "btc/paper").glob("*/*.json"):
        if not CONFIRM <= path.parent.name < LIQUIDATE:
            continue
        row = read(path)
        if row.get("status") == "decision" and (
            not expected or row.get("model_sha256") != expected
        ):
            return False
    return True


def historical_summary(root):
    perps = read(root / "perps/historical-november.json") or read(
        REPO / "research/semester_perps_results.json", {}
    )
    btc = read(root / "btc/historical.json") or read(
        REPO / "research/semester_btc_results.json", {}
    ).get("historical", {})
    out = {}
    if "models" in perps:
        m = perps["models"]
        out["perps"] = {
            "net": m["primary"]["marked_stressed_pnl"],
            "benchmark": m["btc"]["marked_stressed_pnl"],
        }
    if btc:
        b = btc["books"]
        out["btc"] = {"net": b["challenger"]["net"], "benchmark": b["baseline"]["net"]}
    return out


def audit(root, name):
    from semester_btc import verify as verify_btc
    from semester_perps import audit_decision, replay

    try:
        if name == "btc":
            return verify_btc(root / "btc")
        dates = [
            date.fromisoformat(p.parent.name)
            for p in sorted((root / "perps").glob("*/ledger.json"))
        ]
        for day in dates:
            replay(root, day)
        pending = [
            date.fromisoformat(p.parent.name)
            for p in (root / "perps").glob("*/decision.json")
            if not p.with_name("ledger.json").is_file()
        ]
        for day in pending:
            audit_decision(root, day)
        return {
            "ok": True,
            "receipts": len(dates),
            "pending_decisions_verified": len(pending),
            "errors": [],
        }
    except (OSError, KeyError, TypeError, ValueError) as exc:
        return {"ok": False, "errors": [str(exc)]}


def target_receipt(root):
    paths = sorted((root / "perps").glob("????-??-??/decision.json"), reverse=True)
    for path in paths:
        row = read(path)
        orders = row.get("orders", {})
        lane = orders.get("confirmation") or orders.get("development")
        if lane and "reference" in row:
            return row, lane
    return None, None


def strategy_card(root):
    lines = [
        "Kalshi crypto Perps | daily trend and change in BTC implied volatility",
        "Take the sign of each asset's 56-day return and the sign of BTC volatility's three-day change.",
        "Combine their portfolios using inverse 60-day volatility, then offset opposing lots.",
        "Rebalance at 00:01 UTC. Starting equity $1,000. Gross capped by equity and available depth.",
    ]
    row, lane = target_receipt(root)
    if row:
        lines.append(
            "Latest registered targets for "
            + datetime.fromtimestamp(row["arrival"], UTC).isoformat()
        )
        for name in ("primary", "btc"):
            t = lane[name]["target"]
            signed = sum(q * row["reference"][c] for c, q in t.items())
            lots = "  ".join(f"{c} {q:+d}" for c, q in t.items() if q)
            lines.append(f"  {name:<8} net ${signed:,.2f}   {lots or 'flat'}")
    else:
        lines.append("Awaiting the next registered target.")
    return "\n".join(lines)


def operator_status(root, now):
    from semester_btc import status as btc_status
    from semester_perps import report as perps_report

    perps = perps_report(root)
    btc = btc_status(root / "btc", now.timestamp())
    regs = {n: registration(root, n, now) for n in ("perps", "btc")}
    btc_version_valid = audit_btc_versions(root, regs["btc"])
    if not btc_version_valid:
        regs["btc"].update(
            status="paper receipt used a different fitted model", verified=False
        )
    nba = read(root / "nba/summary.json") or read(
        REPO / "research/semester_nba_results.json", {}
    )
    candidates = {
        "perps": perps_candidate(perps, regs["perps"]["verified"]),
        "btc": btc_candidate(btc, regs["btc"]["verified"], now),
    }
    result = assess(candidates, now.date())
    audits = {}
    for name in result["qualified"]:
        audits[name] = audit(root, name)
        if not audits[name]["ok"]:
            candidates[name]["verified"] = False
    if audits:
        result = assess(candidates, now.date())
        result["replay_audits"] = audits
    return {
        "as_of_utc": now.isoformat(),
        "registration": regs,
        "historical": historical_summary(root),
        "portfolio_stats": portfolio_stats(perps, btc),
        "legacy": {
            "ledgers": len(list(LEGACY.glob("*/ledger.json"))),
            "registered_end": "2026-12-26",
            "latest": max(
                (p.parent.name for p in LEGACY.glob("*/ledger.json")), default=None
            ),
        },
        "perps": perps,
        "btc": btc,
        "nba": nba,
        "confirmation": result,
        "worker": read(root / "worker.json", {}),
        "promotion": read(root / "winner.json"),
    }


def headline(result):
    p = result["perps"]
    b = result["btc"]
    lines = [
        "Apex paper study   " + result["as_of_utc"],
        "Study starts " + FIRST + " UTC. Confirmation starts " + CONFIRM + " UTC.",
    ]
    for name, reg in result["registration"].items():
        lines.append(f"{name.upper()} registration   {reg['status']}")
    lines.append(f"Perps   {len(p['daily'])} daily ledger rows")
    if p["daily"]:
        last = p["daily"][-1]
        for name, m in last["models"].items():
            lines.append(
                f"  {name:<10} equity {m['equity']} USD   gross {m['gross']} USD"
            )
    for name, book in b["books"].items():
        lines.append(
            f"BTC {name:<12} fills {book['fills']}   pending {book['pending']}   net {book['net']} USD"
        )
    lines.append(f"NBA screen   {result['nba'].get('status', 'not run')}")
    for name, row in result["confirmation"]["candidates"].items():
        lines.append(
            f"{name.upper()} confirmation   {row['status']}   {row['paired_days']}/56 paired days"
        )
    heartbeat = result["worker"]
    if heartbeat.get("time"):
        age = (
            datetime.fromisoformat(result["as_of_utc"]).timestamp() - heartbeat["time"]
        )
        lines.append(
            f"Worker   {heartbeat.get('state', 'observing')}   last heartbeat {int(age)}s ago"
        )
    if result["promotion"]:
        lines.append("Qualified paper strategy   " + result["promotion"]["winner"])
    return "\n".join(lines)


def run_perps(root):
    from semester_perps import step

    while True:
        try:
            if step(root).get("status") == "flat":
                return
        except (OSError, RuntimeError, ValueError, KeyError):
            LOG.exception("Perps observation failed")
            time.sleep(10)
        seconds = time.time() % 86400
        # Wake precisely for 00:01 arrival and the end of the trade-support window.
        wait = min(
            (boundary - seconds for boundary in (60, 130, 86460) if boundary > seconds),
            default=30,
        )
        time.sleep(min(0.5 if 59 <= seconds <= 66 else 30, max(0.03, wait)))


def child(command, root, btc_sha=None):
    cmd = {
        "perps": ["-m", "semester", "_perps", "--root", str(root)],
        "btc": ["-m", "semester_btc", "paper", "--root", str(root / "btc")],
        "legacy": ["-m", "signal_grid", "paper", "run"],
    }[command]
    log = root / "logs" / (command + ".log")
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a") as stream:
        env = dict(os.environ)
        if command == "btc":
            env["APEX_BTC_MODEL_SHA256"] = btc_sha or "capture-only"
        return subprocess.Popen(
            [sys.executable, "-u", *cmd],
            cwd=REPO,
            env=env,
            stdout=stream,
            stderr=subprocess.STDOUT,
        )


def legacy_finished():
    if not (LEGACY / "2026-11-28/decision.json").is_file():
        return True
    paths = sorted(LEGACY.glob("*/ledger.json"))
    return bool(
        paths
        and paths[-1].parent.name >= "2026-12-26"
        and all(not any(b["lots"].values()) for b in read(paths[-1])["books"].values())
    )


def run(root):
    root = root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    stopping = False

    def stop(*_):
        nonlocal stopping
        stopping = True

    with (root / "worker.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("Another paper worker owns this ledger.")
        seed_btc(root)
        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
        processes, retry = {}, {}
        last_beat = 0
        previous_regs = {}
        try:
            while not stopping:
                now = datetime.now(UTC)
                ts = now.timestamp()
                if ts - last_beat >= 20:
                    previous_regs = {
                        n: registration(root, n, now, create=True)
                        for n in ("perps", "btc")
                    }
                    save(
                        root / "worker.json",
                        {
                            "time": ts,
                            "state": "observing",
                            "pid": os.getpid(),
                            "children": {
                                n: p.pid
                                for n, p in processes.items()
                                if p.poll() is None
                            },
                            "registration": previous_regs,
                        },
                    )
                    last_beat = ts
                for name, process in list(processes.items()):
                    rc = process.poll()
                    if rc is None:
                        continue
                    retry[name] = ts + (60 if rc else 300)
                    if name == "btc" and not rc and now.hour >= 2:
                        retry[name] = min((int(ts) // 86400 + 1) * 86400, ts + 3600)
                    processes.pop(name)
                    if rc:
                        LOG.warning(
                            "%s returned %s; log is in %s", name, rc, root / "logs"
                        )
                wanted = {
                    "perps": previous_regs["perps"]["verified"],
                    "legacy": root == DEFAULT.resolve() and not legacy_finished(),
                    "btc": (
                        previous_regs["btc"]["verified"]
                        or previous_regs["btc"]["status"] == "model unavailable"
                    ),
                }
                for name in ("btc", "perps"):
                    if (
                        previous_regs[name]["status"] == "version mismatch"
                        and name in processes
                    ):
                        processes[name].terminate()
                for name, enabled in wanted.items():
                    if enabled and name not in processes and ts >= retry.get(name, 0):
                        processes[name] = child(
                            name, root, previous_regs["btc"].get("model_sha256")
                        )
                if now.date().isoformat() >= LIQUIDATE and ts >= retry.get(
                    "evaluation", 0
                ):
                    state = operator_status(root, now)
                    result = state["confirmation"]
                    if result["winner"] and not (root / "winner.json").exists():
                        save(
                            root / "winner.json",
                            {
                                **result,
                                "recorded_utc": now.isoformat(),
                                "registrations": state["registration"],
                            },
                        )
                    if state["perps"]["liquidated"] and all(
                        not v["pending"] for v in state["btc"]["books"].values()
                    ):
                        save(root / "final-report.json", state)
                        break
                    retry["evaluation"] = ts + 300
                time.sleep(1)
        finally:
            for p in processes.values():
                if p.poll() is None:
                    p.terminate()
            for p in processes.values():
                try:
                    p.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait()
            save(
                root / "worker.json",
                {"time": time.time(), "state": "stopped", "pid": os.getpid()},
            )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "command",
        choices=(
            "paper",
            "status",
            "report",
            "strategy",
            "research",
            "verify",
            "_perps",
        ),
    )
    p.add_argument("family", nargs="?", choices=("perps", "btc", "nba"))
    p.add_argument("--root", type=Path, default=DEFAULT)
    p.add_argument("--json", action="store_true")
    args = p.parse_args()
    root = args.root.resolve()
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    if args.command == "paper":
        run(root)
    elif args.command == "_perps":
        run_perps(root)
    elif args.command == "research":
        if not args.family:
            p.error(
                "select perps, btc, or nba to reproduce the corresponding historical study"
            )
        if args.family == "btc":
            from semester_btc import research

            summary = research(root / "btc", Path("output/panel"))
        elif args.family == "perps":
            from semester_perps import historical

            summary = historical(root)
        else:
            from semester_nba import run as screen

            summary = screen(root / "nba")
        print(json.dumps(summary, indent=2, allow_nan=False))
    elif args.command == "verify":
        results = {n: audit(root, n) for n in ("perps", "btc")}
        print(json.dumps(results, indent=2))
        if not all(r["ok"] for r in results.values()):
            raise SystemExit(1)
    elif args.command == "strategy":
        print(strategy_card(root))
    else:
        result = operator_status(root, datetime.now(UTC))
        if args.json:
            print(json.dumps(result, indent=2, allow_nan=False))
        elif args.command == "report":
            print(markdown(result))
        else:
            print(headline(result))


if __name__ == "__main__":
    main()
