"""The semester book must preserve causal sizing, proof of execution and capital."""

import sys
from datetime import timedelta
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")
pd = pytest.importorskip("pandas")
pytest.importorskip("sklearn")
pytest.importorskip("duckdb")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "research"))
import semester_perps as p
from signal_grid.paper import finalist_targets


def book(at, bid=1, ask=1):
    return {
        "requested": at,
        "received": at,
        "bids": [[bid, 2000]],
        "asks": [[ask, 2000]],
    }


def test_primary_matches_registered_weights_and_excludes_unpublished_rows(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    seed = pd.DataFrame(p._seed()["rows"]).set_index("day")
    close, iv = seed[list(p.PERPS)], seed.DVOL
    actual = p.signal_weights(close, iv)
    original = finalist_targets(close, close * 0, iv)
    pd.testing.assert_frame_equal(actual["primary"], original["risk_trend+iv"])
    shock = close.copy()
    shock.iloc[-2:] *= 3
    iv = iv.copy()
    iv.iloc[-2:] *= 7
    got = p.signal_weights(shock, iv)
    for k in p.MODELS:
        pd.testing.assert_series_equal(actual[k].iloc[-1], got[k].iloc[-1])
    root = tmp_path / "study"
    day = p.date(2026, 11, 26)
    lookup = p.prepare(day, root)
    assert lookup["inputs_sha256"] and set(lookup["weights"]) == set(p.MODELS)


def test_btc_replicates_primary_target_with_its_own_cash_cap():
    w = {k: dict.fromkeys(p.PERPS, 0.0) for k in p.MODELS}
    w["primary"].update(ETH=-0.124, SOL=-0.11)
    prices = dict.fromkeys(p.PERPS, 10)
    prior = {"primary": {**p.empty_book(), "equity": 500}, "btc": p.empty_book()}
    plans = p.targets_before_arrival(prior, w, prices, False)
    assert plans["primary"]["target"]["ETH"] == -6
    assert plans["btc"]["target"]["BTC"] == -11
    prior["btc"]["equity"] = 35
    assert (
        p.targets_before_arrival(prior, w, prices, False)["btc"]["target"]["BTC"] == -3
    )


def test_pending_unwind_cannot_fund_another_leg_and_prints_are_capped():
    at = 2000
    old = p.empty_book()
    old["lots"]["ETH"] = 1000
    old["cash_by_asset"]["ETH"] = -1000
    target = dict.fromkeys(p.PERPS, 0)
    target["SOL"] = 100
    order = {"capital": 1000, "target": target, "start_lots": old["lots"]}
    books = {c: book(at) for c in p.PERPS}
    allocations = p._reserve(old, "primary", order, books, {})
    assert allocations["SOL"]["budget"] == 0
    trades = {"ETH": [[at + 1, "ask", 1.0, 40]], "SOL": [[at + 1, "bid", 1.0, 100]]}
    output = p.settle(
        old,
        "primary",
        {"order": order, "allocations": allocations},
        books,
        trades,
        {},
        at,
    )
    assert output["lots"]["ETH"] == 960
    assert output["lots"]["SOL"] == 0
    assert output["fees"] == pytest.approx(40 * p.FEE)
    assert output["stress_cost"] == pytest.approx(40 * p.STRESS)


def test_unmarked_inventory_disables_new_risk_and_funding_follows_old_lots():
    at = 2000
    old = p.empty_book()
    old["lots"]["BTC"] = -5
    old["cash_by_asset"]["BTC"] = 50
    rates = {"BTC": [[at - 100, 0.002, 10]]}
    order = {"capital": 1000, "target": old["lots"], "start_lots": old["lots"]}
    allocations = p._reserve(old, "primary", order, {}, p._funding_cash(old, rates))
    v = p.settle(
        old, "primary", {"order": order, "allocations": allocations}, {}, {}, rates, at
    )
    assert v["funding"] == pytest.approx(0.1)
    assert v["equity"] is None and v["gross"] is None
    assert p.liquidation_value(5, {"bids": [[1, 4]], "asks": [[1.01, 5]]}) is None


def test_record_restart_replay_and_stale_windows(tmp_path, monkeypatch):
    at = p.arrival(p.FIRST)
    now = [at - 600]
    monkeypatch.setattr(p.time, "time", lambda: now[0])

    def prepared(day, root):
        last = p.arrival(day) - 60 - 2 * p.DAY
        rows = [
            {
                "day": last + (i - 121) * p.DAY,
                "DVOL": 20 + i / 10,
                **{c: ((880 + i) / 1001) / p.contract_sizes()[c] for c in p.PERPS},
            }
            for i in range(122)
        ]
        model = p._model_from_inputs(day, rows)
        p.save(root / "perps" / "inputs" / (model["inputs_sha256"] + ".json"), rows)
        return model

    monkeypatch.setattr(p, "prepare", prepared)
    monkeypatch.setattr(p, "depth", lambda c: (c, book(at)))
    trades = [
        {
            "ticker": "KXETHPERP",
            "trade_id": "f",
            "created_time": pd.Timestamp(at + 3, unit="s", tz="UTC").isoformat(),
            "taker_side": "bid",
            "price": "1",
            "count": "4.00",
            "is_block_trade": False,
        }
    ]
    monkeypatch.setattr(p, "get_perps_pages", lambda *args, **kw: trades * 2)

    def issued(c, left, right):
        events = range((left // p.DAY) * p.DAY + 5 * 3600, right + 1, 8 * 3600)
        return [[t, 0.0, 1.0] for t in events if t >= left]

    monkeypatch.setattr(p, "daily_rates", issued)

    def tick(t):
        now[0] = t
        p.step(tmp_path, t)

    # During the previous evening, acquire the frozen decision before arrival.
    tick(at - 600)
    f = tmp_path / "perps" / p.FIRST.isoformat()
    assert (
        p._read(f / "decision.json")["orders"]["development"]["primary"]["target"][
            "ETH"
        ]
        == 125
    )
    tick(at)
    assert (f / "reservations.json").exists() and not (f / "transactions.json").exists()
    tick(at + 72)
    out = p.report(tmp_path)["daily"][0]
    assert out["coverage"] == "captured" and out["models"]["primary"]["fills"][
        "ETH"
    ] == [4, 1]
    before = (f / "ledger.json").read_bytes()
    tick(at + 73)
    assert (f / "ledger.json").read_bytes() == before and p.replay(tmp_path, p.FIRST)
    proof = p._read(f / "decision.json")
    inputs = tmp_path / "perps" / "inputs" / (proof["inputs_sha256"] + ".json")
    valid = p._read(inputs)
    p.save(inputs, [{**valid[0], "BTC": 0}, *valid[1:]])
    with pytest.raises(ValueError, match="source records differ"):
        p.replay(tmp_path, p.FIRST)
    p.save(inputs, valid)
    proof["orders"]["development"]["btc"]["target"]["BTC"] += 1
    p.save(f / "decision.json", proof)
    with pytest.raises(ValueError, match="target lots differ"):
        p.replay(tmp_path, p.FIRST)
    proof["orders"]["development"]["btc"]["target"]["BTC"] -= 1
    p.save(f / "decision.json", proof)
    tick(at + 2 * p.DAY + 100)
    next_day = p.FIRST + timedelta(days=1)
    missed = p._read(tmp_path / "perps" / next_day.isoformat() / "ledger.json")
    assert (
        missed["coverage"] == "incomplete"
        and missed["lanes"]["development"]["primary"]["equity"] is None
    )


def test_campaign_transition_starts_flat_even_with_old_inventory():
    old = {k: p.empty_book() for k in p.MODELS}
    old["primary"]["lots"]["BTC"] = -2
    assert p._lanes(p.CONFIRM, {"development": old}) == {
        "development": True,
        "confirmation": False,
    }
    empty = p.targets_before_arrival({}, None, {}, False)
    assert empty["primary"]["capital"] == 1000 and not any(
        empty["primary"]["start_lots"].values()
    )


def test_november_research_in_clean_directory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert not Path("output").exists()

    def no_network(*args, **kwargs):
        pytest.fail("The historical reproduction must work offline")

    monkeypatch.setattr(p.requests.sessions.Session, "request", no_network)
    s = p.historical(Path("semester"))
    receipt = p._read(tmp_path / "semester/perps/historical-november.json")
    assert s["primary"]["marked_stressed_pnl"] == pytest.approx(77.67564776187419)
    assert receipt["legacy_daily_sum"] == pytest.approx(81.3720117605345)
    assert receipt["primary_minus_btc"] == pytest.approx(-1.8201651151453007)
    assert all(not m["residual"] for m in s.values())


def test_reservation_proof_excludes_earlier_trades():
    at = p.arrival(p.FIRST)
    books = {c: book(at) for c in p.PERPS}
    w = {k: dict.fromkeys(p.PERPS, 0.0) for k in p.MODELS}
    w["primary"]["ETH"] = 0.10
    orders = p.targets_before_arrival({}, w, dict.fromkeys(p.PERPS, 1.0), False)
    dec = {"orders": {"development": orders}}
    res = {
        "recorded": at + 2,
        "lanes": {
            "development": {
                k: p._reserve(p.empty_book(), k, v, books, {})
                for k, v in orders.items()
            }
        },
    }
    trades = {"ETH": [[at + 1, "bid", 1.0, 20], [at + 3, "bid", 1.0, 2]]}
    result = p._apply_day({}, p.FIRST, dec, books, trades, {}, res)
    assert result["development"]["primary"]["fills"] == {"ETH": [2, 1.0]}


def test_funding_requires_last_scheduled_payment_and_respects_query_cutoff(monkeypatch):
    at = p.arrival(p.FIRST)
    left = at - p.DAY + 66
    day = p.stamp("2026-12-01")
    rows = [[day + h * 3600, 0.0, 6.0] for h in (5, 13, 21)]
    previous = {"development": {"primary": p.empty_book()}}
    previous["development"]["primary"]["lots"]["BTC"] = 3
    calls = []

    def rates(coin, first, last):
        calls.append((first, last))
        return [r for r in rows if first <= r[0] <= last]

    monkeypatch.setattr(p, "daily_rates", rates)
    # The live estimate may only demand rows already scheduled at the query time.
    before_last = day + 20 * 3600
    assert len(p._rates(previous, at, before_last)["BTC"]) == 2
    assert calls[-1][1] == before_last
    assert len(p._rates(previous, at)["BTC"]) == 3
    rows.pop()
    # The largest interval is below 12 hours; the official 16:00 ET event is absent.
    assert np.diff([left, *[r[0] for r in rows], at + 66]).max() < 43200
    with pytest.raises(
        ValueError, match="Missing scheduled crypto funding payment for BTC"
    ):
        p._rates(previous, at)


def test_dst_funding_clock_switches_from_daylight_to_standard_time():
    day = p.stamp("2026-11-01")
    expected = [[day + h * 3600, 0.0, 6.0] for h in (4, 13, 21)]
    p._validate_rates("BTC", day, day + p.DAY - 1, expected)
    with pytest.raises(ValueError, match="Missing scheduled"):
        p._validate_rates(
            "BTC",
            day,
            day + p.DAY - 1,
            [[day + h * 3600, 0.0, 6.0] for h in (4, 12, 20)],
        )
