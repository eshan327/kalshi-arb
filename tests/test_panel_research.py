"""Regression checks for chronology, one-contract fills and orphan treatment."""

import sys
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")
pd = pytest.importorskip("pandas")
pytest.importorskip("sklearn")
pytest.importorskip("duckdb")
pytest.importorskip("pyarrow")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "research"))

from panel_depth import sweep
from panel_features import (
    FLOW_FEATURES,
    QUOTE_FEATURES,
    REF_FEATURES,
    aggregate_anchors,
    matrix,
)
from panel_search import execution, fees
from vertical_spreads import scan


def test_delayed_side_and_missing_exit():
    f = pd.DataFrame(
        {
            "decision_bid": [0.44],
            "decision_ask": [0.47],
            "exec_ask1": [0.49],
            "exec_bid1": [0.45],
            "exec_bid3": [np.nan],
            "exec_ask3": [np.nan],
            "h": [5],
            "y": [0],
        }
    )
    held = execution(f, "limit", "settle")
    assert held["filled"].tolist() == [[False, True]]
    assert held["net"][0, 1] == pytest.approx(1 - 0.55 - fees(0.55))
    short = execution(f, "cross", "short")
    assert short["missing_exit"].tolist() == [[True, True]]
    assert short["stress"][0, 0] == pytest.approx(-0.49 - fees(0.49) - 0.02)
    assert fees(0.50) == pytest.approx(0.0175)
    f.h = 3
    assert not execution(f, "cross", "short")["filled"].any()


def test_depth_sweeps_fractional_levels():
    assert sweep({56: 0.25, 54: 1}) == pytest.approx(0.25 * 0.44 + 0.75 * 0.46)
    assert np.isnan(sweep({50: 0.25}))


def test_matrix_requires_decision_clock_and_distinct_observations():
    terms = pd.DataFrame({"open_ts": [600]}, index=["A"])
    ticks = pd.DataFrame(
        {"ticker": ["A", "A", "B"], "end_period_ts": [660, 659, 660], "price": [0.3, 0.8, 0.9]}
    )
    m = matrix(ticks, terms, ["price"])["price"]
    assert np.sum(np.isfinite(m)) == 1 and m[0, 1] == pytest.approx(0.3)
    duplicate = pd.concat([ticks, ticks.iloc[:1]], ignore_index=True)
    with pytest.raises(ValueError, match="Duplicate"):
        matrix(duplicate, terms, ["price"])


def test_settlement_anchors_only_after_publication():
    terms = pd.DataFrame(
        {
            "settled_ts": [2.0, 4.0, 6.0, 8.0, 15.0],
            "close_ts": [1, 3, 5, 7, 9],
            "expiration_value": [1] * 5,
        }
    )
    ref = pd.DataFrame({"price": [1, 1, 1, 1, 100]}, index=terms.close_ts)
    anchors = aggregate_anchors(terms, ref)
    matched = pd.merge_asof(
        pd.DataFrame({"t": [8.0, 9.0, 15.0]}),
        anchors,
        left_on="t",
        right_on="published",
        allow_exact_matches=False,
    )
    assert np.isnan(matched.center.iat[0])
    assert matched.published.to_list() == [6.0, 8.0, 8.0]
    assert set(QUOTE_FEATURES + FLOW_FEATURES + REF_FEATURES).isdisjoint(
        {"y", "settled", "expiration_value", "exec_bid1", "exec_ask1"}
    )


@pytest.mark.parametrize(
    ("high_bid", "legs", "pnl"),
    [
        (0.64, 2, 0.60 - fees(0.4) + 0.64 - fees(0.36)),
        (0.45, 1, 0.30 - 0.40 - fees(0.4) - fees(0.3)),
    ],
)
def test_vertical_two_independent_limits(high_bid, legs, pnl):
    rows = []
    for t, lb, la, hb, ha in [
        (600, 0.35, 0.40, 0.60, 0.65),
        (660, 0.38, 0.40, high_bid, high_bid + 0.04),
        (720, 0.30, 0.32, 0.50, 0.52),
    ]:
        rows.extend(
            [
                ("event", 1800, "low", 50, "yes", t, lb, la),
                ("event", 1800, "high", 70, "no", t, hb, ha),
            ]
        )
    f = pd.DataFrame(
        rows, columns=["event", "close", "ticker", "strike", "result", "time", "bid", "ask"]
    )
    counts, ledger = scan(f)
    assert counts["events"] == 1 and ledger[0]["legs"] == legs
    assert ledger[0]["net"] == pytest.approx(pnl)


def test_later_quotes_prints_and_outcome_cannot_change_decision(tmp_path):
    import duckdb
    from panel_data import store_frame
    from panel_features import build_asset

    ticker = "KXDOGE15M-SAMPLE"
    times = np.arange(60, 901, 60)
    quote = pd.DataFrame(
        {
            "ticker": ticker,
            "coin": "DOGE",
            "open_ts": 0,
            "close_ts": 900,
            "end_period_ts": times,
            "result": "yes",
            "yes_bid": 0.4,
            "yes_ask": 0.42,
            "last": 0.41,
            "volume": 10,
            "open_interest": 50,
        }
    )
    flow = pd.DataFrame(
        {
            "ticker": ticker,
            "end_period_ts": times,
            "trade_last": 0.41,
            "trade_vwap": 0.41,
            "trade_low": 0.4,
            "trade_high": 0.42,
            "prints": 2,
            "quantity": 5,
            "yes_qty": 3,
            "no_qty": 2,
        }
    )
    terms = pd.DataFrame(
        [
            {
                "ticker": ticker,
                "close_ts": 900,
                "open_ts": 0,
                "settled_ts": 950,
                "result": "yes",
                "floor_strike": 1,
            }
        ]
    )

    def calculate():
        store_frame(quote, tmp_path / "mirror/quote_history/s.parquet")
        store_frame(quote, tmp_path / "official/s.parquet")
        store_frame(flow, tmp_path / "flow/s.parquet")
        with duckdb.connect() as con:
            f, _ = build_asset(tmp_path, "DOGE", terms, con, pd.DataFrame(columns=["u3", "u15"]))
        return f[f.h == 10].reset_index(drop=True)

    before = calculate()
    quote.loc[quote.end_period_ts > 300, ["yes_bid", "yes_ask", "last"]] = [0.78, 0.81, 0.80]
    flow.loc[flow.end_period_ts > 300, ["trade_last", "trade_vwap", "yes_qty"]] = [0.8, 0.8, 5]
    quote["result"] = terms["result"] = "no"
    after = calculate()
    names = [c for c in QUOTE_FEATURES + FLOW_FEATURES + REF_FEATURES if c in before]
    pd.testing.assert_frame_equal(before[names], after[names])
    assert before.y.iat[0] != after.y.iat[0]
    assert before.exec_ask1.iat[0] != after.exec_ask1.iat[0]


def test_best_distinct_perps_pair_considers_both_legs():
    from perps_relative import pairs

    cross = pd.DataFrame(
        {"coin": ["A", "B", "C"], "short": [22.0, 21.0, -40.0], "long": [23.0, 60.0, 30.0]},
        index=[0, 0, 0],
    )
    ledger, screens = pairs(cross)
    assert len(ledger) == 0
    assert screens.gap.iat[0] == -2
