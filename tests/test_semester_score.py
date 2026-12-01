"""Tests for frozen, paired comparison of the semester paper books."""

import sys
from datetime import date
from pathlib import Path

import pytest

pytest.importorskip("numpy")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "research"))

from semester_calendar import confirmation_dates
from semester_score import assess


def book(edge=1.0):
    days = {
        d: {"net": edge, "benchmark": 0.25, "scheduled": 1, "observed": 1}
        for d in confirmation_dates()
    }
    return {"days": days, "flat": True, "expected": 56, "verified": True}


def test_no_early_promotion_and_incremental_winner():
    candidates = {"perps": book(), "btc": book(0.5)}
    assert assess(candidates, date(2027, 2, 23))["winner"] is None
    report = assess(candidates, date(2027, 2, 24))
    assert report["winner"] == "perps"
    assert report["candidates"]["perps"]["daily_lower_95_usd"] == pytest.approx(0.75)
    assert report["candidates"]["btc"]["incremental_usd"] == pytest.approx(14.0)
    assert assess({"btc": book(0.20)}, date(2027, 2, 24))["winner"] is None


def test_missing_day_unknown_mark_coverage_and_liquidation():
    close = date(2027, 2, 25)
    first = next(confirmation_dates())
    for missing in (None, float("nan")):
        b = book()
        b["days"][first]["net"] = missing
        assert assess({"perps": b}, close)["winner"] is None
    b = book()
    for d in list(b["days"])[:12]:
        b["days"][d]["observed"] = 0
    assert assess({"perps": b}, close)["winner"] is None
    b = book()
    b["flat"] = False
    assert assess({"perps": b, "btc": book()}, close)["winner"] is None
    b = book()
    b["verified"] = False
    assert assess({"perps": b}, close)["winner"] is None


def test_liquidation_costs_are_part_of_perps_confirmation():
    pytest.importorskip("pandas")
    pytest.importorskip("duckdb")
    from semester import perps_candidate

    def row(d, pnl, bench):
        return {
            "date": d,
            "phase": "confirmation",
            "coverage": "captured",
            "models": {"primary": {"pnl": pnl}, "btc": {"pnl": bench}},
        }

    paper = {
        "daily": [row("2027-02-23", 2, 1), row("2027-02-24", -3, -1)],
        "liquidated": True,
    }
    out = perps_candidate(paper, True)
    assert list(out["days"].values()) == [
        {"net": -1, "benchmark": 0, "scheduled": 1, "observed": 1}
    ]
    paper["daily"].append(row("2027-02-25", None, 0))
    assert perps_candidate(paper, True)["days"]["2027-02-23"]["net"] is None


def test_registered_btc_model_and_late_registration(tmp_path):
    pytest.importorskip("pandas")
    pytest.importorskip("duckdb")
    import json
    from datetime import UTC, datetime

    from semester import audit_btc_versions, registration, seed_btc

    seed_btc(tmp_path)
    registered = registration(
        tmp_path, "btc", datetime(2026, 12, 20, tzinfo=UTC), create=True
    )
    assert registered["verified"]
    receipt = tmp_path / "btc/paper/2026-12-30/first.json"
    receipt.parent.mkdir(parents=True)
    receipt.write_text(json.dumps({"status": "decision", "model_sha256": "modified"}))
    assert not audit_btc_versions(tmp_path, registered)
    receipt.write_text(
        json.dumps({"status": "decision", "model_sha256": registered["model_sha256"]})
    )
    assert audit_btc_versions(tmp_path, registered)
    late = registration(
        tmp_path / "late", "perps", datetime(2026, 12, 31, tzinfo=UTC), create=True
    )
    assert not late["verified"]
    assert not (tmp_path / "late/registered/perps.json").exists()
