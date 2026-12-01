"""Regression coverage for timing, persistent fills and family-wise comparisons."""

import sys
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")
pd = pytest.importorskip("pandas")
pytest.importorskip("sklearn")
pytest.importorskip("duckdb")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "research"))
from signal_grid.binary import asof
from signal_grid.carry import common_unit
from signal_grid.checks import simultaneous
from signal_grid.liquidation import reconcile
from signal_grid.perps import replay, weights


def test_published_history_strictly_precedes_decision():
    frame = pd.DataFrame({"outcome": [0, 1]}, index=[100, 103])
    np.testing.assert_allclose(
        asof(frame, [99, 100, 101, 103, 104], "outcome"), [np.nan, np.nan, 0, 0, 1], equal_nan=True
    )


def test_cross_sectional_ties_stay_flat_and_cap_concentrated_targets():
    s = pd.DataFrame([[1, 1, 1, 1], [1, 2, 3, np.nan]])
    w = weights(s, "neutral", 1)
    np.testing.assert_allclose(w.iloc[0], [0, 0, 0, 0])
    np.testing.assert_allclose(w.iloc[1], [-0.25, 0, 0.25, 0])
    ties = pd.DataFrame([[1, 1, 1, 2]])
    balanced = weights(ties, "balanced", 1)
    np.testing.assert_allclose(balanced, [[-1 / 12, -1 / 12, -1 / 12, 0.25]])
    assert common_unit(0.02, 0.05) == pytest.approx(0.10)


def test_partial_fills_retry_and_unwind_at_adverse_price():
    # Two lots enter across two days, and the timed liquidation can absorb one.
    f = {
        "mid": np.full((2, 1), 100.0),
        "lot": np.ones(1),
        "sizing": np.full((2, 1), 100.0),
        "buy": np.ones((2, 1)),
        "sell": np.ones((2, 1)),
        "ask": np.full((2, 1), 101.0),
        "bid": np.full((2, 1), 99.0),
        "fund": np.full((2, 1), 0.1),
        "nxt": np.full((2, 1), 100.0),
        "lastbuy": np.ones(1),
        "lastsell": np.ones(1),
        "lastask": np.array([101.0]),
        "lastbid": np.array([99.0]),
        "idx": np.array([0, 86400]),
        "assets": ["TEST"],
    }
    result = replay(np.full((2, 1), 0.2), f)
    np.testing.assert_allclose(result["q"].ravel(), [1, 2])
    assert result["residual"] == 100
    tape = pd.DataFrame([{"ts": 172810, "side": "ask", "lots": 1, "px": 98}])
    rates = pd.DataFrame({"mark": [100], "rate": [0.001]}, index=[172800])
    result = reconcile(result, f, ([tape], [rates]))
    assert result["residual"] == 0
    assert result["funding"].sum() == pytest.approx(-0.4)
    assert result["stress"].sum() == pytest.approx(-5 - 0.4 - (202 + 99 + 98) * 0.0017)


def test_duplicate_strategies_share_bootstrap_samples():
    x = np.arange(30.0) % 5 - 2
    bounds = simultaneous({"first": x, "second": x, "cash": x * 0}, 3)
    assert bounds["first"] == bounds["second"] < 0
    assert bounds["cash"] == 0


def test_opposing_sleeves_net_before_execution_and_require_same_side_votes():
    from signal_grid.ensembles import portfolios

    dates = pd.RangeIndex(90)
    long = pd.DataFrame({"asset": 0.20}, index=dates)
    short = -long
    close = pd.DataFrame({"asset": np.linspace(100.0, 130.0, 90)}, index=dates)
    group = portfolios({"long": long, "short": short, "weak": long * 0.5}, close)
    assert (group["equal_long+short"] == 0).all().all()
    assert group["agree_long+short+weak"].iloc[-1, 0] == pytest.approx(0.1 / 3)
    assert group["risk_long+short"].iloc[-1, 0] == pytest.approx(0)
    assert group["risk_long+short"].iloc[10, 0] == 0


def test_paper_fill_caps_both_book_and_post_observation_volume():
    from signal_grid.paper import execution

    book = {"requested": 100, "received": 101, "asks": [[103, 1], [101, 2]], "bids": [[99, 2]]}
    tape = [
        (100.5, "bid", 120, 10),
        (101.5, "ask", 90, 9),
        (105, "bid", 102, 10),
        (161, "bid", 130, 9),
    ]
    assert execution(5, book, tape, 100) == (3, 102)
    assert execution(-5, book, tape, 100) == (-2, 90)
    assert execution(1, {**book, "received": 106}, tape, 100) == (0, None)
    assert execution(1, book, [], 100) == (0, None)
    assert execution(1, {**book, "bids": [[110, 2]]}, tape, 100) == (0, None)


def test_price_consensus_cannot_trade_through_negative_fill_value():
    from signal_grid.ensembles import binary_edges

    base = [
        (k, np.array([0.08, 0.07]), np.array([-0.02, -0.03]))
        for k in ("ridge", "boost", "flow", "impact", "relative_move", "prior_error")
    ]
    base.append(("fill_value", np.array([0.01, -0.02]), np.array([-0.01, 0.01])))
    edges = {k: (yes, no) for k, yes, no in binary_edges(base)}
    assert edges["unanimous_fill_gate"][0][0] == pytest.approx(0.08)
    assert max(s[1] for s in edges["unanimous_fill_gate"]) < 0
