"""Protect the NBA diagnostic against mismatched games, late strike selection and optimistic quotes."""

import sys
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "research"))
from semester_nba import fees, match_pairs, screen_pair


def test_pairs_require_same_team_game_and_pretip_listing():
    game = "New York vs Minnesota Pro Basketball game originally scheduled for Nov 19, 2026"
    common = {
        "custom_strike": {"basketball_team": "nyk"},
        "open_time": "1970-01-01T00:00:00Z",
        "close_time": "1970-01-01T00:10:00Z",
    }
    w = {
        **common,
        "ticker": "W-NYK",
        "event_ticker": "W",
        "yes_sub_title": "New York",
        "rules_primary": f"If New York wins the {game}, then the market resolves to Yes.",
    }

    def spread(k, **changes):
        return {
            **common,
            "ticker": f"S-{k}",
            "event_ticker": "S",
            "floor_strike": k,
            "strike_type": "greater",
            "rules_primary": f"If New York wins by more than {k} points in the {game}, then the market resolves to Yes.",
            **changes,
        }

    s = {
        "event_ticker": "S",
        "markets": [
            spread(0.5, open_time="1970-01-01T00:01:01Z"),
            spread(0.5, custom_strike={"basketball_team": "min"}),
            spread(0.5, rules_primary="Only points in regulation count."),
            spread(0.5, event_ticker="OTHER"),
            spread(-0.5),
            spread(2.5),
            spread(1.5),
        ],
    }
    result = match_pairs({"event_ticker": "W", "markets": [w]}, s, 60)
    assert [(p["team"], p["spread"]) for p in result] == [("nyk", "S-1.5")]


def test_fee_and_net_screen_require_matching_prior_completed_minutes():
    def bar(t, bid, ask):
        return {
            "end_period_ts": t,
            "yes_bid": {"close_dollars": bid},
            "yes_ask": {"close_dollars": ask},
        }

    w = [bar(t, ".40", ".50") for t in (0, 60, 120, 180, 240)]
    s = [
        bar(0, ".90", ".91"),
        bar(59, ".90", ".91"),
        bar(60, ".54", ".55"),
        bar(120, ".60", ".61"),
        bar(180, ".70", ".65"),
        bar(240, ".90", ".91"),
    ]
    result = screen_pair({"win": "W", "spread": "S", "close": 240}, w, s, 0)
    assert fees(Decimal(".50")) == Decimal(".0175")
    assert fees(Decimal(".50001")) == Decimal(".01759")
    assert result["minutes"] == result["gross_positive"] == 2
    assert result["net_positive"] == 1
    assert result["first"]["ts"] == 120
    assert Decimal(result["first"]["margin_usd"]) == Decimal(".0457")
