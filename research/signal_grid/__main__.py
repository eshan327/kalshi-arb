"""Reproduce registered research selections, execution checks and evidence."""

import argparse
import hashlib
import json
import zipfile
from pathlib import Path

from . import (
    binary,
    book,
    carry,
    context,
    data,
    events,
    november,
    paper,
    perps,
    portfolio_replication,
    venue,
)


def november_inputs():
    venue.collect("2026-11-01", "2026-11-26")
    november.references()


def evidence():
    root = data.ROOT
    outputs = sorted([*root.glob("*-results.json"), *root.glob("*.csv")])
    required = {
        "perps",
        "replication",
        "november",
        "event",
        "event-post",
        "book",
        "carry",
        "binary",
        "binary-october",
        "balanced",
        "learned",
        "blend",
        "portfolio",
        "portfolio-confirm",
        "paper-clock",
        "blend-commodity-october",
    }
    missing = required - {p.name.removesuffix("-results.json") for p in outputs}
    if missing:
        raise ValueError(f"Missing evaluations: {sorted(missing)}")
    inputs = {}
    for pattern in (
        "perps/*/*.json",
        "context/positioning/*/*.json",
        "reference/source/*.json",
        "november-panel/source/*.json",
        "november-panel/volatility-source.json",
    ):
        for p in sorted(root.glob(pattern)):
            item = json.loads(p.read_text())
            inputs[str(p.relative_to(root))] = {
                k: v
                for k, v in item.items()
                if k in ("url", "source", "sha256", "available", "rows")
            }
    inputs["context"] = json.loads((root / "context/official-sources.json").read_text())
    from panel_data import TRADE_REPO, TRADE_SHA

    inputs["market_data_releases"] = {TRADE_REPO: TRADE_SHA, book.REPO: book.REV}
    inputs["processed_inputs_sha256"] = {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for folder in (
            "quotes",
            "prints",
            "kalshi",
            "events",
            "book",
            "november",
            "terminal",
            "unwind",
        )
        for p in sorted((root / folder).glob("**/*"))
        if p.is_file()
    }
    for filename in ("transfer-flow.parquet", "transfer-prints.parquet", "fx-usdt.parquet"):
        inputs["processed_inputs_sha256"][filename] = hashlib.sha256(
            (root / filename).read_bytes()
        ).hexdigest()
    dest = Path(__file__).resolve().parents[1] / "signal_universe_evidence.zip"
    tmp = dest.with_suffix(".tmp")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for p in outputs:
            archive.write(p, p.name)
        first = root / "paper" / "2026-11-28" / "decision.json"
        if first.exists():
            archive.write(first, "paper-first-decision.json")
            for p in sorted((root / "paper" / "reference").glob("*/*.json")):
                archive.write(p, "paper-source/" + str(p.relative_to(root / "paper" / "reference")))
        archive.write(Path(__file__).with_name("selection.json"), "selection.json")
        archive.writestr("sources.json", json.dumps(inputs, sort_keys=True, allow_nan=False))
    with zipfile.ZipFile(tmp) as archive:
        if archive.testzip():
            raise ValueError("Corrupt evidence archive")
    tmp.replace(dest)
    print(dest)


def main():
    jobs = {
        "paper": {"run": paper.run, "status": paper.status},
        "collect": {
            "quotes": data.quotes,
            "prints": data.prints,
            "transfer-tail": data.transfer_tail,
            "october-prints": lambda: data.prints(replication=True),
            "perps": data.perps,
            "extra": lambda: data.perps(data.EXTRA, "2022-10"),
            "context": context.collect,
            "kalshi": venue.collect,
            "november": november_inputs,
            "book": book.inputs,
            "november-panel": portfolio_replication.collect,
        },
        "select": {
            "binary": binary.select,
            "blend": lambda: binary.select(combined=True),
            "portfolio": lambda: perps.selection("portfolio"),
            "book": book.select,
            "perps": perps.selection,
            "learned": lambda: perps.selection("learned"),
            "balanced": lambda: perps.selection("balanced"),
            "carry": carry.select,
        },
        "evaluate": {
            "binary": binary.evaluate,
            "blend": lambda: binary.evaluate(combined=True),
            "portfolio": lambda: perps.evaluate("portfolio"),
            "commodity-october": binary.commodity_confirmation,
            "binary-october": lambda: binary.evaluate(replication=True),
            "book": book.evaluate,
            "perps": perps.evaluate,
            "learned": lambda: perps.evaluate("learned"),
            "balanced": lambda: perps.evaluate("balanced"),
            "replication": perps.replicate,
            "carry": carry.evaluate,
            "november": november.evaluate,
            "portfolio-confirm": portfolio_replication.evaluate,
            "paper-clock": paper.feasibility,
            "events": events.run,
            "events-post": lambda: events.run(after=True),
        },
    }
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name, actions in jobs.items():
        commands.add_parser(name).add_argument("study", choices=actions)
    commands.add_parser("evidence")
    args = parser.parse_args()
    if args.command == "evidence":
        evidence()
        return
    result = jobs[args.command][args.study]()
    if args.command == "select" or (args.command == "paper" and args.study == "status"):
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
