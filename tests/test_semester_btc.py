import json
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "research"))

import pytest
from semester_btc import (
    CONFIRM,
    FIRST,
    features,
    fee,
    logit,
    result_cash,
    score_order,
    status,
)
from semester_btc_data import persist
from semester_btc_paper import slots


def final_receipt(t, value=1):
    return {
        "ticker": "sample",
        "status": "finalized",
        "result": "scalar",
        "settlement_value_dollars": str(value),
        "settlement_ts": datetime.fromtimestamp(t + 305, UTC).isoformat(),
    }


def test_external_feature_is_signed_change_and_baseline_uses_same_rows():
    row = {
        "book": [0.44, 0.46],
        "cf": 0.47,
        "pm": {"book": [0.69, 0.71]},
        "prior_pm": {"book": [0.64, 0.66]},
    }
    offset, values = features(row)
    assert offset == pytest.approx(logit(0.45))
    assert values == pytest.approx([1, logit(0.47) - offset, logit(0.70) - logit(0.65)])
    row["prior_pm"] = None
    assert features(row) is None


def test_execution_requires_cap_and_confirming_print_on_selected_side():
    s = {"side": "no", "cap": 0.51, "trade": True}
    assert score_order(s, [0.48, 0.50], []) == ("limit_miss", None)
    assert score_order(s, [0.52, 0.54], [(1, "a", "yes", 0.48)]) == ("print_miss", None)
    assert score_order(s, [0.52, 0.54], [(1, "a", "no", 0.48)]) == ("print_miss", None)
    event, price = score_order(s, [0.52, 0.54], [(1, "a", "no", 0.50)])
    assert (event, price) == ("fill", 0.50)
    assert fee(0.5) == 0.0175
    assert result_cash(0, "no", 0.5) == pytest.approx(0.4725)


def test_status_counts_missed_windows_and_resets_both_books(tmp_path):
    old = FIRST + 600
    t = CONFIRM + 600

    def entry(ts):
        return {
            "decision": ts,
            "outcome": None,
            "status": "decision",
            "books": {
                "baseline": {"event": "abstain", "signal": {"side": "no"}},
                "challenger": {
                    "event": "fill",
                    "signal": {"side": "yes"},
                    "price": 0.5,
                },
            },
        }

    persist(tmp_path / "paper" / "2026-12-02" / f"{old}.json", entry(old))
    path = tmp_path / "paper" / "2026-12-30" / f"{t}.json"
    persist(path, entry(t))
    snapshot = status(tmp_path, CONFIRM + 7300)
    assert snapshot["coverage"]["2026-12-30"] == {
        "scheduled": 8,
        "observed": 1,
        "missed": 7,
        "pending": 1,
    }
    assert snapshot["paired_daily"]["2026-12-30"] is None
    assert snapshot["books"]["baseline"]["equity"] == 1000
    assert snapshot["books"]["challenger"]["equity"] is None
    row = json.loads(path.read_text())
    row["input"] = {"ticker": "sample"}
    row["settlement"] = final_receipt(t)
    row["settlement_receipt"] = t + 310
    row["outcome"] = 1
    persist(path, row)
    snapshot = status(tmp_path, CONFIRM + 7300)
    assert snapshot["books"]["challenger"]["equity"] == pytest.approx(1000.4725)
    assert snapshot["books"]["challenger"]["fills"] == 1
    assert list(slots(CONFIRM))[-1] + 300 == CONFIRM + 7200


def test_verifier_recomputes_model_costs_and_rejects_tampering(tmp_path):
    import hashlib
    import math

    from semester_btc import BOOKS, PROTOCOL, signal, verify
    from semester_btc_paper import adjudicate, fair_from_fixes

    t = FIRST + 600
    raw = {
        "protocol": PROTOCOL,
        "coefficients": {"baseline": [2, 0], "challenger": [2, 0, 0]},
    }
    persist(tmp_path / "model.json", raw)
    digest = hashlib.sha256((tmp_path / "model.json").read_bytes()).hexdigest()
    (tmp_path / "freeze.sha256").write_text(digest)
    fixes = [[k, 60000 + math.sin(k) * 2] for k in range(t - 302, t - 1)]
    row = {
        "ticker": "sample",
        "cf_record": {"fixes": fixes, "strike": 60000, "recv": t + 2},
        "cf": fair_from_fixes(fixes, t, 60000),
        "book": [0.48, 0.50],
        "kalshi_bar": {
            "pair": [0.48, 0.5],
            "end": t,
            "recv": t + 1,
            "bid": ".48",
            "ask": ".5",
        },
        "pm": {"book": [0.49, 0.50], "observed": t - 1, "recv": t - 0.5},
        "prior_pm": {"book": [0.50, 0.51], "observed": t - 31, "recv": t - 30.5},
    }
    depth = {
        "requested": t + 60,
        "received": t + 60.4,
        "levels": {"yes": [[0.48, 2]], "no": [[0.51, 9]]},
    }
    tape = {
        "received": t + 63,
        "prints": [{"ts": t + 61, "id": "test", "side": "yes", "yes": 0.5, "qty": 2}],
    }
    books = {}
    for n in BOOKS:
        order = signal(row, raw["coefficients"][n])
        fill = adjudicate(order, depth, tape["prints"])
        assert fill["event"] == "fill"
        books[n] = {
            "signal": order,
            **fill,
            "pnl": result_cash(1, order["side"], fill["price"]),
        }
    path = tmp_path / "paper" / "2026-12-02" / f"{t}.json"
    receipt = {
        "decision": t,
        "status": "decision",
        "input": row,
        "books": books,
        "model_sha256": digest,
        "decision_receipt": t + 3,
        "settlement": final_receipt(t),
        "depth": depth,
        "tape": tape,
        "outcome": 1,
        "settlement_receipt": t + 310,
    }
    persist(path, receipt)
    assert verify(tmp_path)["fills_verified"] == 2
    assert verify(tmp_path)["ok"]
    receipt["books"]["baseline"]["fee"] = 0
    persist(path, receipt)
    assert not verify(tmp_path)["ok"]


def test_durable_depth_resumes_from_tape_without_another_book_request(
    tmp_path, monkeypatch
):
    import semester_btc_paper as live

    from data import kalshi_rest

    t = FIRST + 600
    depth = {
        "received": t + 60.4,
        "requested": t + 60,
        "levels": {"yes": [[0.48, 1]], "no": [[0.51, 1]]},
    }
    row = {
        "decision": t,
        "input": {"ticker": "sample"},
        "depth": depth,
        "books": {
            "baseline": {
                "signal": {"side": "yes", "cap": 0.50, "trade": True},
                "event": "submitted",
            }
        },
    }
    path = tmp_path / "r.json"

    def no_depth(*args, **kwargs):
        raise AssertionError("must reuse received historical depth")

    monkeypatch.setattr(kalshi_rest, "_get_json", no_depth)
    monkeypatch.setattr(kalshi_rest, "get_market_trades", lambda **kw: [])
    monkeypatch.setattr(live, "wait_until", lambda t: None)
    live.execute(path, row)
    assert row["books"]["baseline"]["event"] == "print_miss"
    assert json.loads(path.read_text())["depth"] == depth


def test_provisional_result_waits_for_official_final_cash_and_can_reverse(
    tmp_path, monkeypatch
):
    from semester_btc_paper import receipt_value, settle

    from data import kalshi_rest

    t = FIRST + 600
    path = tmp_path / "paper" / "2026-12-02" / f"{t}.json"
    original = {
        "decision": t,
        "status": "decision",
        "input": {"ticker": "sample"},
        "outcome": None,
        "books": {
            "baseline": {"event": "fill", "signal": {"side": "yes"}, "price": 0.5},
            "challenger": {"event": "fill", "signal": {"side": "no"}, "price": 0.5},
        },
    }
    persist(path, original)
    market = final_receipt(t)
    market.update(status="determined", result="yes")
    monkeypatch.setattr(kalshi_rest, "_get_json", lambda url: {"market": market})
    import semester_btc_paper as live

    monkeypatch.setattr(live.time, "time", lambda: t + 400)
    settle(tmp_path, t + 400)
    assert json.loads(path.read_text()) == original
    market.update(status="finalized", result="no", settlement_value_dollars="0")
    settle(tmp_path, t + 400)
    reconciled = json.loads(path.read_text())
    assert receipt_value(reconciled) == 0
    assert reconciled["books"]["challenger"]["pnl"] == pytest.approx(0.4725)
    persist(path, original)
    market.update(status="finalized", result="scalar", settlement_value_dollars=".37")
    settle(tmp_path, t + 400)
    reconciled = json.loads(path.read_text())
    assert receipt_value(reconciled) == pytest.approx(0.37)
    assert reconciled["books"]["challenger"]["pnl"] == pytest.approx(0.1025)
    assert reconciled["books"]["baseline"]["pnl"] == pytest.approx(-0.1575)


def test_default_verifier_treats_registered_smoke_as_outside_campaign(tmp_path):
    from semester_btc import verify
    from semester_btc_paper import verify as diagnostic

    root = tmp_path / "semester-smoke" / "btc"
    t = FIRST - 86400 + 600
    registration = {"decision": t, "registered": t - 200}
    persist(root / "smoke-registration.json", registration)
    persist(
        root / "paper" / "2026-12-01" / f"{t}.json",
        {"decision": t, "status": "capture_only", "books": {}},
    )
    assert not verify(root)["ok"]
    assert diagnostic(root, diagnostic_registration=registration)["ok"]
