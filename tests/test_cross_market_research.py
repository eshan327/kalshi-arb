"""Cross-market research regressions for archived quotes, timing and bounded paper fills."""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from data.kalshi_rest import candle_close

pd = pytest.importorskip("pandas")
pytest.importorskip("sklearn")
pytest.importorskip("duckdb")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "research"))
from cross_market_paper import END, START, schedule, within_cap
from hourly_archive import candle
from perps_portability import unpack
from reverse_hourly import reverse_order
from weekly_cohorts import observed_entry, targets


def test_archive_preserves_zero_and_recent_price_priority():
    bar = {
        "end_period_ts": 60,
        "yes_ask": {"close": "0.75"},
        "yes_bid": {"close_dollars": "0.0000", "close": "0.10"},
    }
    assert candle([bar], 60) == [0, 0.75]
    assert candle_close(bar, "missing") is None


def test_each_level_must_be_inside_paper_limit():
    levels = [["0.70", "0.5"], ["0.50", "0.5"]]
    assert within_cap(levels, 0.4) is None
    assert within_cap(levels, 0.5) == pytest.approx(0.4)


def test_two_sided_ranks_require_four_and_no_trade_at_flat_score():
    m = {"A": 3.0, "B": 2.0, "C": 1.0, "D": 1000.0}
    assert targets(pd.Series([2, 2, 2, 2], index=m), m) == {}
    assert targets(pd.Series([4, 3, 2, 1], index=m), m) == {"D": 0, "C": -100, "B": 50, "A": 33}
    assert observed_entry(
        [[1, "a", "ask", 99, 2.0], [2, "b", "bid", 80, 3.0], [3, "c", "bid", 15, 4.0]], 1, 70, 3.0
    ) == pytest.approx((33, 3.0))


def test_reverse_pricing_pays_for_model_uncertainty():
    legs = [
        SimpleNamespace(Index="low", floor=99.0, bid=0.30, ask=0.32),
        SimpleNamespace(Index="high", floor=101.0, bid=0.25, ask=0.27),
    ]
    order = reverse_order(100.0, 0.49, 0.51, legs, 0.000001, 0.01)
    assert order[1:4] == ("low", True, 0.32)
    assert reverse_order(100.0, 0.3, 0.6, legs, 0.000001, 0.01) is None


def test_complete_forward_window_has_distinct_decision_clocks():
    checks = list(schedule())
    assert all(START <= t < END for t, _, _ in checks)
    assert len({t for t, _, _ in checks}) == len(checks)
    assert sum(k == "gold" for _, _, k in checks) == 28 * 96
    assert sum(k == "hourly" for _, _, k in checks) == 28 * 24
    assert checks == sorted(checks)
    assert unpack(None, "trades").empty


def test_complete_race_basket_gate_charges_each_leg():
    import numpy as np
    from race_baskets import proposals

    b = np.array([[0.12] * 5, [0.70, 0.60, 0, 0, 0]])
    a = np.array([[0.15] * 5, [0.72, 0.62, 0.5, 0.5, 0.5]])
    margin, yes, legs, valid = proposals(b, a)
    assert valid.tolist() == [True, True]
    assert yes.tolist() == [True, False]
    assert legs.sum(axis=1).tolist() == [5, 2]
    assert np.all(margin > 0.01)


def test_quarterly_carry_retains_one_sided_position_cost_and_pnl():
    from quarterly_carry import DAY, evaluate

    start = 28 * DAY
    end = start + 90 * DAY
    fund = pd.DataFrame({"rate": 0.0, "mark": 100.0}, index=range(0, end + 1, 8 * 3600))
    book = {
        "prior": 100.0,
        "spot_buy": 100.0,
        "spot_sell": 99.0,
        "spot_buysize": 50.0,
        "spot_sellsize": 50.0,
        "perp_sell": 100.0,
        "perp_buy": 101.0,
        "perp_sellsize": 0.0,
        "perp_buysize": 50.0,
    }
    row = evaluate("Kalshi", "BTC", start, end, book, book, fund, None, 1.0, 0.006)
    assert not row["complete"] and row["spot_qty"] == 10 and row["perp_qty"] == 0
    assert row["basis"] == -10 and row["stress"] < row["net"] < 0


def test_race_can_recover_abstention_outcomes_once(tmp_path, monkeypatch):
    import json

    import fixing_campaign as campaign

    dest = tmp_path / "race.jsonl"
    dest.write_text(
        json.dumps({"event": "registered", "close": 0})
        + "\n"
        + json.dumps({"event": "decision", "tickers": ["race-A", "race-B"]})
        + "\n"
    )
    monkeypatch.setattr(
        campaign,
        "_get_json",
        lambda url: {"market": {"result": "scalar", "settlement_value_dollars": "0.50"}},
    )
    assert not campaign.settle_recorded(dest)
    saved = dest.read_text()
    last = json.loads(saved.splitlines()[-1])
    assert (
        last["payouts"] == {"A": 0.5, "B": 0.5} and last["paper_entries"] == 0 and last["net"] == 0
    )
    assert not campaign.settle_recorded(dest) and dest.read_text() == saved
