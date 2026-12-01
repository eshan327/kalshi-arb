"""Payoff, time-alignment and execution regressions for the independent studies."""

import json
import sys
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")
pd = pytest.importorskip("pandas")
pytest.importorskip("sklearn")
pytest.importorskip("duckdb")
pytest.importorskip("pyarrow")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "research"))

from coin_race import decisions, forecast
from hedged_funding import projected, tradable, trade
from hourly_implied import signal
from panel_search import fees
from perps_momentum import tape_fill, weights
from range_replication import event_terms, makercost, simulate


def test_replication_is_covered_for_subcent_outcomes():
    r = pd.DataFrame(
        {
            "ticker": ["range", "a", "b", "c"],
            "kind": ["between", "greater", "greater", "greater"],
            "floor": [100.0, 99.99, 100.0, 100.99],
            "cap": [100.99, None, None, None],
        }
    )
    _, twins = event_terms(r)
    assert twins.iloc[0].tolist() == ["range", "a", "c"]
    for x in (99.0, 99.99, 99.995, 100.0, 100.99, 100.995, 101.0):
        payout = int(not 100 <= x <= 100.99) + int(x > 99.99) + int(x <= 100.99)
        assert payout >= 2


def test_post_requires_trade_through_and_preserves_missing_hedge():
    class Tape:
        def read(self, *_):
            return [
                [61.1, "a", "yes", 0.45, 2],
                [61.2, "b", "no", 0.49, 2],
                [62.1, "c", "yes", 0.46, 2],
            ]

    legs = [("r", "no", 0.55), ("l", "yes", 0.6), ("u", "no", 0.7)]
    idx = [120]
    bid = pd.DataFrame({"r": [0.4], "l": [0.58], "u": [np.nan]}, index=idx)
    ask = pd.DataFrame({"r": [0.46], "l": [0.61], "u": [np.nan]}, index=idx)
    terms = pd.DataFrame({"result": [0, 1, 1]}, index=["r", "l", "u"])
    got = simulate(legs, "post", 60, bid, ask, terms, Tape(), False)
    assert [r["leg"] for r in got] == [0, 1]
    assert got[0]["fee"] == pytest.approx(makercost(0.55))
    assert got[1]["price"] == 0.61

    class Touch:
        def read(self, *_):
            return [[61.1, "a", "yes", 0.45, 2]]

    assert simulate(legs, "post", 60, bid, ask, terms, Touch(), False) == []


def test_hourly_threshold_rounding_gap():
    t = pd.DataFrame({"floor": [99.99, 100.0, 100.01]}, index=["low", "equal", "high"])
    b = pd.Series([0.90, 0.84, 0.75], index=t.index)
    a = b + 0.02
    out = signal(100.0, 0.39, 0.4, t, (b, a))
    assert out["cover"][3] in ("low", "high")
    assert out["cover"][3] != "equal"


def test_coin_race_probabilities_and_price_caps():
    rng = np.random.default_rng(29)
    x = forecast(
        np.full(5, 0.5), np.ones(5), np.ones(5), rng.normal(0, 0.001, (1440, 5)), 5
    )
    assert all(p.sum() == pytest.approx(1) for p in x.values())
    assert (
        forecast(np.full(5, 0.5), np.ones(5), np.ones(5), rng.normal(size=(719, 5)), 5)
        is None
    )
    f = pd.DataFrame(
        {
            "close": [1000] * 2,
            "h": [5] * 2,
            "ticker": ["B", "A"],
            "market": [0.5, 0.5],
            "perp": [0.85, 0.1],
            "bid": [0.5, 0.5],
            "ask": [0.52, 0.52],
            "b1": [0.48, 0.48],
            "a1": [0.54, 0.54],
            "payout": [0, 0.5],
        }
    )
    g = decisions(f, {"h": 5, "model": "perp", "mix": 0, "edge": 0.02, "spread": 0.05})
    assert len(g) == 1 and g.iloc[0].ticker == "A" and not g.iloc[0]["fill"]
    f["b1"] = 0.51
    g = decisions(f, {"h": 5, "model": "perp", "mix": 0, "edge": 0.02, "spread": 0.05})
    assert g.iloc[0].net == pytest.approx(0.5 - 0.49 - fees(0.49))


def test_short_funding_cash_marks_and_spot_minimum():
    f = pd.DataFrame(
        {"ts": np.arange(0, 10 * 86400, 8 * 3600), "rate": 0.001, "mark": 10.0}
    )
    t = 8 * 86400
    past = projected(f, t)
    f.loc[f.ts >= t - 3599, "rate"] = 1
    assert past == pytest.approx(projected(f, t))
    m = {"size": "1", "minimum": "1", "spot_increment": "0.1", "spot_min": "1"}
    out = trade(
        "X",
        m,
        f,
        (0, {"bid": 10.0, "high": 10.0}, 200),
        86400,
        {"low": 11.0, "ask": 11.0},
    )
    assert out["basis"] == 0 and out["funding"] == pytest.approx(0.03)
    assert out["fees"] == pytest.approx(21 * 0.0072)
    assert not tradable({"bid": 1, "ask": 1.1, "high": 0.99, "volume": 20}, m, True)


def test_relative_weights_and_partial_tape_fill(tmp_path):
    mom = pd.Series([1, 2, 3, 4, 5], index=list("ABCDE"))
    w = weights(mom, "relative")
    assert w.sum() == 0 and w.abs().sum() == 400 and w["E"] == 100
    p = tmp_path / "tape" / "X" / "60.json"
    p.parent.mkdir(parents=True)
    p.write_text(
        json.dumps(
            [
                [60.2, "a", "ask", 10, 4.9],
                [61, "b", "bid", 2, 5.1],
                [61.1, "c", "bid", 1, 5.3],
            ]
        )
    )
    done, price = tape_fill(tmp_path, "X", 60, 5, 5.2)
    assert done == 3 and price == pytest.approx((2 * 5.2 + 5.3) / 3)


def test_partial_fixings_ignore_unpublished_prices_and_split_ties():
    from fixing_race import payout, project

    cl = 1800
    rng = np.random.default_rng(123)
    grid = pd.DataFrame(
        np.exp(np.cumsum(rng.normal(0, 0.0001, (600, 5)), axis=0)),
        index=np.arange(cl - 600, cl),
    )
    opens = np.ones(5)
    p = project(grid, cl, opens)
    assert p is not None
    grid.loc[cl - 31 :] = 100
    np.testing.assert_array_equal(project(grid, cl, opens), p)
    assert payout(np.array([0.01, 0.01, 0.01, 0.001, 0])).tolist() == [
        0.33,
        0.33,
        0.33,
        0.0,
        0.0,
    ]
    assert project(grid.drop(index=cl - 45), cl, opens) is None


def test_paper_recovery_never_invents_fill(tmp_path, monkeypatch):
    import panel_forward as runner

    path = tmp_path / "paper.jsonl"
    records = [
        {"event": "registered", "decision": 10, "close": 910},
        {"event": "decision", "ticker": "X", "signal": True},
    ]
    path.write_text("".join(json.dumps(r) + "\n" for r in records))
    monkeypatch.setattr(runner.time, "time", lambda: 2000.0)
    monkeypatch.setattr(
        runner, "_get_json", lambda *_: pytest.fail("No fill to reconcile")
    )
    assert not runner.reconcile(path)
    last = json.loads(path.read_text().splitlines()[-1])
    assert last["entries"] == 0 and last["net"] == 0
    before = path.read_text()
    assert not runner.reconcile(path) and path.read_text() == before


def test_momentum_closeout_uses_adverse_quote_size_and_funding():
    from momentum_exit import close_lots

    data = {
        "rates": [(3, 0.02), (5, 0.02)],
        "terminal_bid": 0.98,
        "terminal_ask": 1.02,
        "trades": [
            (1, "a", "ask", 9, 1.0, 1.0),
            (2, "b", "bid", 1, 1.02, 1.05),
            (4, "c", "bid", 12, 1.04, 1.01),
        ],
    }
    log, stats = close_lots(-3, 1.0, data)
    assert [(e["delta"], e["price"]) for e in log] == [(1, 1.05), (2, 1.04)]
    assert stats["funding"] == pytest.approx(0.04)
    assert stats["net_change"] == pytest.approx(-0.05 - 0.08 + 0.04 - 0.0012 * 3.13)
    assert stats["remaining"] == 0


def test_passive_pair_and_adverse_unpaired_fills():
    from passive_binary import apply, limits

    caps = limits(0.48, 0.52)
    assert caps == pytest.approx((0.45, 0.45))
    tape = [(1, "a", "no", 0.45, 1), (2, "b", "yes", 0.56, 1)]
    strict = apply(tape, 1, caps, False)
    assert strict["sides"] == "no" and strict["stress"] < -0.45
    touched = apply(tape, 1, caps, True)
    assert touched["fills"] == 2
    assert touched["gross"] == pytest.approx(0.1)
    assert limits(0.2, 0.33) is None
    assert apply([(1, "a", "no", 0.44, 0.5)], 0, caps, False)["fills"] == 0


def test_gated_momentum_waits_for_independent_second_window(tmp_path):
    from perps_momentum import gated_fill

    ticker = "EXAMPLE"
    tape = tmp_path / "tape" / ticker
    tape.mkdir(parents=True)
    (tape / "1000.json").write_text(
        json.dumps([[1001, "a", "bid", 3, 1.0], [1059, "b", "ask", 100, 1.0]])
    )
    late = tmp_path / "gated_quotes" / ticker
    late.mkdir(parents=True)
    (late / "1120.json").write_text(json.dumps(["1.04", "1.05"]))
    (tape / "1120.json").write_text(json.dumps([[1121, "c", "bid", 1, 1.07]]))
    assert gated_fill(tmp_path, ticker, 1000, 8, 1.0, False) == (3, 3, 1.05, 1.05)
    assert gated_fill(tmp_path, ticker, 1000, 8, 1.0, True) == (3, 1, 1.05, 1.07)


def test_paper_depth_and_settlement_limit_inventory_and_charge_funding():
    from momentum_depth import sweep
    from momentum_paper_exit import cash

    assert sweep([(1.0, 2), (1.05, 1)], 5) == {
        "lots": 3,
        "vwap": pytest.approx(3.05 / 3),
    }
    long = cash(2, 1.0, 1.10, [0.01, 0.02])
    short = cash(-2, 1.0, 1.10, [0.01, 0.02])
    assert long["funding"] == pytest.approx(-0.06)
    assert short["funding"] == pytest.approx(0.06)
    assert long["stressed"] == pytest.approx(0.20 - 0.06 - 4.2 * 0.0017)
    assert short["net"] == pytest.approx(-0.20 + 0.06 - 4.2 * 0.0012)
