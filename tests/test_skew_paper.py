"""Execution, collateral, provenance and retries for the separate W28 BTC paper accounts."""

from datetime import timedelta
from pathlib import Path
import sys

import pytest

np = pytest.importorskip("numpy")
pd = pytest.importorskip("pandas")
pytest.importorskip("sklearn")
pytest.importorskip("duckdb")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "research"))
import skew_paper as sk


def source(root, day):
    at = sk.s.arrival(day)
    last = at - 60 - 2 * sk.DAY
    returns = np.r_[np.linspace(0.0001, 0.0006, 27), -0.08]
    closes = 50000.0 * np.exp(np.r_[0.0, np.cumsum(returns)])
    rows = [
        {"day": last + (i - 28) * sk.DAY, **{c: float(v) for c in sk.s.PERPS}}
        for i, v in enumerate(closes)
    ]
    h = sk.s._input_hash(rows)
    sk.save(root / "perps" / "inputs" / (h + ".json"), rows)
    sk.save(
        root / "perps" / day.isoformat() / "decision.json",
        {"arrival": at, "as_of": last, "recorded": at - 800, "inputs_sha256": h},
    )
    return h, rows


def market(root, d, buy, sell):
    at = sk.s.arrival(d)
    shared = root / "perps" / d.isoformat()
    sk.save(
        shared / "depth.json",
        {
            "BTC": {
                "requested": at + 0.1,
                "received": at + 1,
                "bids": [[5.0, 1000]],
                "asks": [[5.01, 1000]],
            }
        },
    )
    ticks = [[at + 1.5, "ask", 4.0, 100], [at + 1.5, "bid", 6.0, 100]]
    if buy:
        ticks.append([at + 3, "bid", 5.02, buy])
    if sell:
        ticks.append([at + 3, "ask", 4.99, sell])
    sk.save(shared / "transactions.json", {"BTC": ticks})


def posted(root, d):
    at = sk.s.arrival(d)
    rates = [[at - sk.DAY - 60 + h * 3600, 0.001, 5.0] for h in [5, 13, 21]]
    shared = root / "perps" / d.isoformat()
    sk.save(
        shared / "risk-funding.json", {"through": at - 600, "rates": {"BTC": rates}}
    )
    sk.save(shared / "funding.json", {"BTC": rates})


def test_skew_signal_matches_pandas_and_detects_future_inputs(tmp_path):
    d = sk.s.FIRST
    h, rows = source(tmp_path, d)
    w, ref = sk.weights(rows, d)
    independent = np.sign(
        np.log(pd.DataFrame(rows)[list(sk.s.PERPS)]).diff().tail(28).skew()
    )
    assert w == {
        "w28": float(independent.mean()),
        "magnitude_long": abs(float(independent.mean())),
        "btc_only": float(independent.BTC),
        "cash": 0.0,
    }
    assert ref == rows[-1]["BTC"] * 0.0001
    with pytest.raises(ValueError, match="D-2"):
        sk.weights([*rows, {**rows[-1], "day": rows[-1]["day"] + sk.DAY}], d)


def test_registered_targets_partial_fills_funding_and_terminal_retry(
    tmp_path, monkeypatch
):
    root = tmp_path
    day = sk.s.FIRST
    at = sk.s.arrival(day)
    h, rows = source(root, day)
    monkeypatch.setattr(sk.s, "LIQUIDATE", day + timedelta(days=1))
    monkeypatch.setattr(
        sk, "daily_rates", lambda *args: pytest.fail("All held posted funding supplied")
    )
    monkeypatch.setattr(
        sk, "get_perps_pages", lambda *args, **kw: pytest.fail("No network required")
    )
    market(root, day, 3, 2)
    sk.step(root, at - 600)
    assert sk.verify(root) == {"decisions_verified": 1, "ledgers_verified": 0}
    folder = root / "skew" / day.isoformat()
    state = sk.read(folder / "decision.json")
    assert (
        state["weights"]["w28"] == -1
        and state["orders"]["magnitude_long"]["target"]["BTC"] > 0
    )
    sk.step(root, at + 2)
    sk.step(root, at + 72)
    ledger = sk.read(folder / "ledger.json")
    assert ledger["accounts"]["w28"]["fills"]["BTC"] == [-2, 4.99]
    assert ledger["accounts"]["magnitude_long"]["fills"]["BTC"] == [3, 5.02]
    assert not ledger["accounts"]["cash"]["fills"]
    original = (folder / "ledger.json").read_bytes()
    sk.step(root, at + 73)
    assert (folder / "ledger.json").read_bytes() == original
    for i in [1, 2]:
        d = day + timedelta(days=i)
        t = sk.s.arrival(d)
        posted(root, d)
        market(root, d, 1 if i == 1 else 10, 0 if i == 1 else 10)
        sk.step(root, t - 600)
        sk.step(root, t + 2)
        sk.step(root, t + 72)
        if i == 1:
            actual = sk.read(root / "skew" / d.isoformat() / "ledger.json")["accounts"]
            assert actual["w28"]["funding"] == pytest.approx(0.03)
            assert (
                actual["w28"]["lots"]["BTC"] == -1
                and actual["magnitude_long"]["lots"]["BTC"] == 3
            )
            assert not sk.status(root)["complete"]
    assert sk.verify(root) == {"decisions_verified": 3, "ledgers_verified": 3}
    assert sk.status(root)["complete"] and all(
        v["btc_lots"] == 0 for v in sk.status(root)["accounts"].values()
    )
    # Alter the original signal bytes: the offline verifier must reject even if all P&Ls still match.
    sk.save(
        root / "skew" / "inputs" / (h + ".json"), [{**rows[0], "BTC": 0.01}, *rows[1:]]
    )
    with pytest.raises(ValueError, match="digest"):
        sk.verify(root)


def test_missed_window_cannot_backfill_and_missing_payment_blocks(tmp_path):
    day = sk.s.FIRST
    t = sk.s.arrival(day)
    market(tmp_path, day, 10, 10)
    sk.step(tmp_path, t + 75)
    reg = sk.read(tmp_path / "skew" / day.isoformat() / "decision.json")
    assert reg["status"] == "missed" and reg["orders"] == {}
    assert (
        sk.status(tmp_path)["missed_windows"] == 1
        and sk.verify(tmp_path)["ledgers_verified"] == 1
    )
    b = sk.initial()
    b["w28"]["lots"]["BTC"] = 1.0
    rate = [[t - 60 + h * 3600, 0.001, 5.0] for h in [5, 13]]
    with pytest.raises(ValueError, match="Missing scheduled"):
        sk.validate_rates(b, t + 66, t + sk.DAY + 66, {"BTC": rate})


def test_another_worker_holds_mutation_lock(tmp_path):
    folder = tmp_path / "skew"
    folder.mkdir()
    with (folder / "worker.lock").open("a") as f:
        sk.fcntl.flock(f, sk.fcntl.LOCK_EX | sk.fcntl.LOCK_NB)
        sk.step(tmp_path, sk.s.arrival(sk.s.FIRST) - 600)
    assert not (folder / "registration.json").exists()


def test_late_reservation_cannot_convert_witnessed_prints(tmp_path):
    d = sk.s.FIRST
    t = sk.s.arrival(d)
    source(tmp_path, d)
    market(tmp_path, d, 100, 100)
    sk.step(tmp_path, t - 600)
    sk.step(tmp_path, t + 71)
    r = sk.read(tmp_path / "skew" / d.isoformat() / "ledger.json")
    assert r["coverage"] == "missed" and all(
        not x["fills"] for x in r["accounts"].values()
    )
    assert sk.verify(tmp_path)["ledgers_verified"] == 1
    target = tmp_path / "skew" / d.isoformat() / "reservation.json"
    v = sk.read(target)
    v["recorded"] = t + 2
    sk.save(target, v)
    with pytest.raises(ValueError, match="Allocation"):
        sk.verify(tmp_path)


def test_independent_code_receipt_preserves_existing_registration_and_decision(
    tmp_path,
):
    day = sk.s.FIRST
    t = sk.s.arrival(day)
    source(tmp_path, day)
    sk.step(tmp_path, t - 600)
    base = tmp_path / "skew"
    original = [
        (p, p.read_bytes())
        for p in (base / "registration.json", base / day.isoformat() / "decision.json")
    ]
    code = base / "code-receipt.json"
    code.unlink()  # Model the pre-existing, registered paper book at upgrade.
    sk.step(tmp_path, t - 500)
    assert all(p.read_bytes() == before for p, before in original)
    reg = sk.read(code)
    assert reg["recorded"] == t - 500
    sk.step(tmp_path, t - 400)
    assert sk.read(code) == reg
    reg["sha256"]["research/signal_grid/paper.py"] = "0" * 64
    sk.save(code, reg)
    for use in [lambda: sk.step(tmp_path, t - 300), lambda: sk.verify(tmp_path)]:
        with pytest.raises(ValueError, match="execution code receipt"):
            use()
