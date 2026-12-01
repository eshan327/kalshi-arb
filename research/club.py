"""Club paper accounts and the historical results used to select them."""

import argparse
import json
import signal
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from zipfile import ZipFile

import semester
import skew_paper


def paper(root):
    children = []
    stopping = False

    def stop(*_):
        nonlocal stopping
        stopping = True

    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, stop)
    try:
        for mod in ("semester", "skew_paper"):
            children.append(
                subprocess.Popen(
                    [sys.executable, "-m", mod, "paper", "--root", str(root)]
                )
            )
        while not stopping and children:
            for proc in children.copy():
                status = proc.poll()
                if status is None:
                    continue
                if status:
                    raise SystemExit(status)
                children.remove(proc)
            if children:
                time.sleep(1)
    finally:
        for proc in children:
            if proc.poll() is None:
                proc.terminate()
        for proc in children:
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


def comparisons():
    base = Path(__file__).with_name("validation")
    with ZipFile(base / "crypto_perps.zip") as z:
        result = json.loads(z.read("results.json"))
    pairs = {
        "Eight-asset trend, Jul 1–Nov 26": {
            "net": result["trend"]["net"],
            "benchmark": result["trend_btc"]["net"],
        }
    }
    with ZipFile(base / "models.zip") as z:
        ml = json.loads(z.read("followup-results.json"))["observable.baseline"]["00:01"]
    pairs["Daily-data ML ensemble, Jul 1–Nov 26"] = {
        "net": ml["net"],
        "benchmark": ml["btc"],
    }
    with ZipFile(base / "skew_extension.zip") as z:
        full = json.loads(z.read("full_expected.json"))
    pairs["BTC skew breadth, Jul 1–Nov 30"] = {
        "net": full["w28"]["net"],
        "benchmark": full["magnitude_long"]["net"],
    }
    return pairs


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument(
        "action", choices=("paper", "status", "strategy", "report", "verify")
    )
    cli.add_argument("--root", type=Path, default=semester.DEFAULT)
    cli.add_argument("--json", action="store_true")
    args = cli.parse_args()
    root = args.root.resolve()
    if args.action == "paper":
        paper(root)
        return
    skew = skew_paper.status(root)
    if args.action == "verify":
        out = {book: semester.audit(root, book) for book in ("perps", "btc")}
        if skew["registered"]:
            out["skew"] = {"ok": True, **skew_paper.verify(root)}
        print(json.dumps(out, indent=2))
        if not all(item["ok"] for item in out.values()):
            raise SystemExit(1)
        return
    if args.action == "strategy":
        path = root / "skew" / str(skew["latest_decision"]) / "decision.json"
        print(
            "BTC skew breadth | trade BTC in proportion to the balance of positive and negative 28-day return skews across the listed coins."
        )
        if path.exists():
            record = json.loads(path.read_text())
            print(
                "Latest pretrade targets",
                skew["latest_decision"],
                {k: v["target"]["BTC"] for k, v in record["orders"].items()},
            )
        print(
            "Crypto trend | equally weight the signs of eight 56-day underlying returns on Kalshi Perps."
        )
        print(semester.strategy_card(root))
        print(
            "BTC 15-minute | compare Kalshi/CF probabilities with a model that adds the 30-second external quote change; buy a one-lot side only when its estimated edge covers costs."
        )
        return
    state = semester.operator_status(root, datetime.now(UTC))
    state["skew"] = skew
    state["extended_history"] = comparisons()
    if args.json:
        print(json.dumps(state, indent=2, allow_nan=False))
        return
    if args.action == "status":
        print(semester.headline(state))
        print(
            "Skew paper | latest decision",
            skew["latest_decision"],
            "| latest ledger",
            skew["latest_ledger"],
        )
        return
    print(semester.markdown(state))


if __name__ == "__main__":
    main()
