import json
from datetime import UTC, datetime

import pytest

import historical_data
from forward_signal import observe
from research_markouts import markouts
from research_signals import apply_frozen, evaluate, feature_row, perp_forecast, screen, study


def iso(ts):
    return datetime.fromtimestamp(ts, UTC).isoformat()


def test_batch_export_drops_after_close_bars_and_omits_trades(tmp_path, monkeypatch):
    monkeypatch.setattr(historical_data, "KALSHI_ENV", "prod")
    markets = [
        {
            "ticker": f"T{i}",
            "open_time": iso(900 + i * 900),
            "close_time": iso(1800 + i * 900),
            "settlement_ts": iso(1810 + i * 900),
            "result": "yes",
        }
        for i in range(2)
    ]
    monkeypatch.setattr(
        historical_data, "get_historical_cutoff", lambda: {"market_settled_ts": iso(10)}
    )
    monkeypatch.setattr(historical_data, "get_settled_markets", lambda *a, **kw: markets)

    def batch(tickers, start, end):
        assert (tickers, start, end) == (["T0", "T1"], 900, 2700)
        return {"T0": [{"end_period_ts": 1800}, {"end_period_ts": 1860}], "T1": []}

    monkeypatch.setattr(historical_data, "get_batch_candlesticks", batch)
    dest = tmp_path / "history"
    report = historical_data.export_15m("GOLD", iso(900), iso(2800), dest, skip_trades=True)
    assert report["missing_minute_candles"] == 29
    assert report["trades"] is None and not (dest / "trades.jsonl").exists()
    assert json.loads((dest / "candles.jsonl").read_text())["candle"]["end_period_ts"] == 1800


def test_perp_forecast_requires_contiguous_past_only():
    mids = {60 * i: 100 + i / 100 for i in range(62)}
    p = perp_forecast(mids, 3000, 3600, 5)
    assert 0.5 < p < 1
    mids[3660] = 1
    assert perp_forecast(mids, 3000, 3600, 5) == p
    del mids[120]
    assert perp_forecast(mids, 3000, 3600, 5) is None


def test_signal_decision_precedes_execution_and_outcome():
    row = feature_row("X", 3600, (0.39, 0.41), 0.8)
    original = screen(row, 0.8)
    assert original["side"] == "yes" and original["limit_price_cents"] == 41
    row.update(outcome=0, future_quote=(0.38, 0.42))
    summary, signals = evaluate([row], {}, 1)
    assert signals == [original] and summary["outside_limit"] == 1
    row.update(future_quote=(0.37, 0.40), outcome=1)
    summary, signals = evaluate([row], {}, 1)
    assert signals == [original] and summary["net_proxy_dollars"] == 0.58
    assert screen(row, 0.20)["side"] == "no"
    assert screen(row, 0.40) is None


def test_study_purges_late_labels_and_freezes_model(tmp_path, monkeypatch):
    import research_signals

    rows = []
    for i in range(4):
        r = feature_row(str(i), (i + 1) * 900, (0.3, 0.4), 0.8)
        r.update(outcome=1, settled=(i + 1) * 900 + 310, future_quote=(0.34, 0.36))
        rows.append(r)
    boundary = 2000
    monkeypatch.setattr(research_signals, "observations", lambda h, p: (rows, {"eligible": 4}))
    (tmp_path / "source.json").write_text('{"asset":"BTC"}')
    results = study(tmp_path, tmp_path, iso(boundary), tmp_path / "first")
    assert results["crossing"] == 1 and results["train"]["markets"] == 1
    assert results["holdout"]["markets"] == 2
    model = json.loads((tmp_path / "first/model.json").read_text())
    before = model["slope"], model["offsets"]
    rows[-1]["outcome"] = 0
    applied = apply_frozen(model, tmp_path, tmp_path, iso(boundary), tmp_path / "later")
    assert (model["slope"], model["offsets"]) == before
    assert applied["holdout"]["model_brier"] != results["holdout"]["model_brier"]
    with pytest.raises(ValueError, match="after training"):
        apply_frozen(model, tmp_path, tmp_path, iso(1900), tmp_path / "bad")


def test_markouts_exclude_snapshot_breaks_and_charge_both_spreads_and_fees():
    row = {
        "segment": 1,
        "pressure": 1,
        "flow": 1,
        "spot": 100,
        "bid": 49,
        "ask": 51,
        "bid_size": 1,
        "ask_size": 1,
    }
    grid = {("X", t): dict(row) for t in (60, 61, 66)}
    assert markouts(grid)["pressure_5s"]["net_round_trip_cents"] == -6
    grid["X", 66]["segment"] = 2
    assert not markouts(grid)


def test_forward_observation_records_actual_receipt_clock(monkeypatch):
    import forward_signal

    now = [1500.0]
    monkeypatch.setattr(forward_signal.time, "time", lambda: now[0])
    monkeypatch.setattr(
        forward_signal.time, "sleep", lambda seconds: now.__setitem__(0, now[0] + seconds)
    )
    monkeypatch.setattr(forward_signal, "KALSHI_ENV", "prod")
    market = {"ticker": "X", "open_time": iso(900), "close_time": iso(1800)}
    monkeypatch.setattr(forward_signal, "get_open_markets", lambda _: [market])
    monkeypatch.setattr(
        forward_signal,
        "get_market_candlesticks",
        lambda *a, **kw: [
            {
                "end_period_ts": 1500,
                "yes_bid": {"close_dollars": ".4"},
                "yes_ask": {"close_dollars": ".42"},
            }
        ],
    )

    def get_perps(*a, **kw):
        now[0] += 2
        return {
            "ticker": "KXBTCPERP",
            "candlesticks": [
                {
                    "end_period_ts": 1500 - i * 60,
                    "bid": {"close": 100 - i / 10},
                    "ask": {"close": 100.1 - i / 10},
                }
                for i in range(61)
            ],
        }

    monkeypatch.setattr(forward_signal, "get_perps", get_perps)
    monkeypatch.setattr(
        forward_signal, "_get_json", lambda *_: {"orderbook_fp": {"no_dollars": [["0.59", "2"]]}}
    )
    log = observe({"asset": "BTC", "trained_before": iso(500), "slope": 1, "offsets": []})
    assert log["signal"]["decision_ts"] == 1503
    assert log["one_contract_marketable"] and log["book_received_ts"] > 1503


def test_volatility_windows_score_only_complete_non_crossing_quarters():
    from research_perps import volatility_scores

    quotes = {60 * i: (100 + i / 10, 100.1 + i / 10) for i in range(121)}
    scores = volatility_scores(quotes, boundary=5400)
    assert scores["train"]["windows"] == 1
    assert scores["holdout"]["windows"] == 2
    del quotes[5460]
    assert volatility_scores(quotes, 5400)["holdout"]["windows"] == 0


def test_archive_dollar_fields_empty_perp_side_and_fee_reserve():
    from research_signals import fee, quote, scheduled_fee

    assert quote({"yes_bid": {"close": "0.1230"}, "yes_ask": {"close": "0.1400"}}, True) == (
        0.123,
        0.14,
    )
    assert quote({"bid": {"close": "0.0000"}, "ask": {"close": "1.20"}}, False) is None
    assert historical_data._price("0.0000", allow_empty_side=True) is None
    with pytest.raises(ValueError):
        historical_data._price("0.0000")
    assert scheduled_fee(0.5) == 0.0175 and fee(0.5) == 0.02


def test_stale_rule_limit_costs_and_missing_exit(monkeypatch):
    from pathlib import Path

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "research"))
    from holdout import execute, stale_side

    pair = (0.48, 0.50)
    assert stale_side(pair, pair, 100.05, 100.0) == "yes"
    assert stale_side(pair, (0.46, 0.48), 100.05, 100.0) is None
    args = ("ETH", "ticker", "day", 100, "no", 0.52)
    assert execute(*args, (0.47, 0.49))["status"] == "outside_limit"
    completed = execute(*args, pair, (0.40, 0.42))
    assert completed["net"] == pytest.approx(0.58 - 0.52 - 0.0175 - 0.0171)
    missing = execute(*args, pair)
    assert missing["status"] == "missing_exit" and missing["net"] < -0.52
    assert missing["stressed"] == pytest.approx(missing["net"] - 0.02)


def test_fix_projection_rejects_late_publications_and_missing_window(monkeypatch):
    from pathlib import Path

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "research"))
    from tick_holdout import NS, current, projected, second

    seconds = {s: [(s, 100.0)] for s in range(41, 86)}
    seconds[41].append((86, 99999.0))
    seconds[86] = [(86, 99999.0)]
    assert projected(seconds, 85, 100) == 100.0
    for s in range(81, 86):
        del seconds[s]
    assert projected(seconds, 85, 100) is None
    assert second(NS + 1) == 2
    grid = {2: (NS + 1, 100), 5: (5 * NS, 900)}
    assert current(grid, 1) is None and current(grid, 2)[1] == 100
    assert current(grid, 4) is None


def test_read_timeout_retry_is_bounded_and_resigns(monkeypatch):
    from data import kalshi_rest

    signed = []
    monkeypatch.setattr(kalshi_rest.time, "sleep", lambda _: None)
    monkeypatch.setattr(kalshi_rest, "PUBLIC_MAX_RETRIES", 1)
    monkeypatch.setattr(
        kalshi_rest, "get_api_auth_headers", lambda method, path: signed.append(path) or {}
    )

    def timeout(*args, **kwargs):
        raise kalshi_rest.requests.ReadTimeout()

    monkeypatch.setattr(kalshi_rest._public_session, "get", timeout)
    with pytest.raises(kalshi_rest.requests.ReadTimeout):
        kalshi_rest._get_json("https://test.invalid/quotes", authenticated=True)
    assert signed == ["/quotes", "/quotes"]


def test_residual_model_freezes_features_and_purges_crossing_labels(monkeypatch):
    from pathlib import Path

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "research"))
    from residual_pricing import features, fit, score

    x = feature_row("first", 3600, (0.49, 0.51), 0.7)
    x.update(outcome=1, previous_quote=(0.49, 0.51), future_quote=(0.45, 0.47), settled=4000)
    y = dict(x, market_ticker="second", outcome=0)
    model = fit([x, y])
    assert model["coefficients"] == [0.0] * 4
    assert features(dict(x, outcome=0, future_quote=(0.01, 0.99))) == features(x)
    with pytest.raises(ValueError, match="after all training settlements"):
        score({"overlap": [x]}, model)


def test_cf_observer_fixes_decision_before_delayed_book_and_settlement(tmp_path, monkeypatch):
    import asyncio
    from pathlib import Path

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "research"))
    import forward_cf

    clock = [900.0]
    monkeypatch.setattr(forward_cf, "KALSHI_ENV", "prod")
    monkeypatch.setattr(forward_cf.time, "time", lambda: clock[0])

    async def until(ts):
        clock[0] = ts

    async def stream(*args):
        await asyncio.Event().wait()

    monkeypatch.setattr(forward_cf, "until", until)
    monkeypatch.setattr(forward_cf, "run_market_streamer", stream)
    monkeypatch.setattr(
        forward_cf,
        "get_live_market_info",
        lambda: {"ticker": "X", "close_time": iso(1800), "floor_strike": 100.0},
    )
    monkeypatch.setattr(
        forward_cf,
        "compute_live_pricing_snapshot",
        lambda **kwargs: {"ready": True, "p_model": 0.8},
    )
    path = tmp_path / "forward.jsonl"

    def read(route, params):
        if route.endswith("/candlesticks"):
            return {
                "ticker": "X",
                "candlesticks": [
                    {
                        "end_period_ts": 1500,
                        "yes_bid": {"close_dollars": ".49"},
                        "yes_ask": {"close_dollars": ".51"},
                    }
                ],
            }
        if route.endswith("/orderbook"):
            assert clock[0] == 1560 and json.loads(path.read_text())["status"] == "signal"
            return {"orderbook_fp": {"no_dollars": [[".50", "1"]]}}
        assert len(path.read_text().splitlines()) == 2 and clock[0] > 1800
        return {"market": {"ticker": "X", "result": "yes", "settlement_ts": iso(1805)}}

    monkeypatch.setattr(forward_cf, "_signed_get", read)
    asyncio.run(forward_cf.observe("XRP", path, None))
    rows = list(map(json.loads, path.read_text().splitlines()))
    assert rows[0]["decision_ts"] == 1501 and rows[1]["simulated_entry"] == 0.5
    assert rows[2]["contracts"] == 1 and rows[2]["paper_net"] == 0.48


def test_optional_signed_public_reads_validate_destination_and_reject_redirects(monkeypatch):
    from data import kalshi_rest

    monkeypatch.setattr(kalshi_rest, "KALSHI_SIGN_PUBLIC_READS", True)
    with pytest.raises(ValueError, match="official Kalshi"):
        kalshi_rest._get_json("https://elsewhere.invalid/trade-api/v2/markets")
    seen = {}

    class Redirect:
        status_code = 302

        def raise_for_status(self):
            pass

    def get(url, **kwargs):
        seen.update(kwargs)
        return Redirect()

    monkeypatch.setattr(kalshi_rest._public_session, "get", get)
    monkeypatch.setattr(kalshi_rest, "get_api_auth_headers", lambda *a: {"test": "signature"})
    with pytest.raises(ValueError, match="redirect"):
        kalshi_rest._get_json("https://external-api.kalshi.com/trade-api/v2/markets")
    assert seen["headers"] == {"test": "signature"} and not seen["allow_redirects"]


def test_metal_basis_uses_only_published_nondelayed_past_anchors(monkeypatch):
    from pathlib import Path

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "research"))
    from metals_pricing import past_bases, prices

    t = 6000
    anchors = {s: (s + 5, s / 10000) for s in range(900, 5500, 900)}
    anchors[5400] = t, -50.0
    anchors[6300] = 6301, 80.0
    assert past_bases(anchors, t) == [0.45, 0.36, 0.27, 0.18]
    four, last = prices(100, 100, 0.0001, [0.0, 0.0, 0.0, 0.0])
    assert four == last == 0.5
