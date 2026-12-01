import sys
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")
pd = pytest.importorskip("pandas")
pytest.importorskip("duckdb")
pytest.importorskip("sklearn")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "research"))
from validation import crypto_perps as portfolio


def test_residual_ranking_only_uses_completed_inputs():
    close, *_ = portfolio.history()
    t = portfolio.FIRST
    initial = portfolio.residual_weights(close)
    mask = close.index >= t - portfolio.DAY
    close.loc[mask, "BTC"] *= 3
    close.loc[mask, "LTC"] *= 0.2
    changed = portfolio.residual_weights(close)
    pd.testing.assert_frame_equal(initial.loc[:t], changed.loc[:t])
    assert (initial.abs().sum(axis=1) <= 1 + 1e-10).all()
    assert initial.abs().max().max() <= 0.25 + 1e-10


def test_full_kalshi_study_reconciles_to_flat_cash_and_separate_btc():
    summary, ledger, exits = portfolio.run(portfolio.history())
    assert ledger.day.nunique() == 149 and exits
    for book in summary.values():
        assert book["flat"]
        assert sum(book["by_asset"].values()) == pytest.approx(book["net"])
    trend = summary["trend"]
    assert trend["net"] == pytest.approx(235.15535411276915)
    assert summary["trend_btc"]["net"] == pytest.approx(210.41347999385653)
    assert trend["excess"] == pytest.approx(trend["net"] - summary["trend_btc"]["net"])
    assert summary["cash"]["net"] == 0


def test_learned_forward_uses_archive_seconds_and_rejects_missing_minutes(
    tmp_path, monkeypatch
):
    import learned_targets

    date = portfolio.FIRST
    ts = np.arange(date, date + portfolio.DAY, 60)
    tape = pd.DataFrame(
        {
            k: np.full(len(ts), 1.0)
            for k in (
                "open",
                "high",
                "low",
                "close",
                "volume",
                "notional",
                "prints",
                "buy",
                "buy_notional",
            )
        }
    )
    tape["ts"] = ts
    monkeypatch.setattr(learned_targets, "archive", lambda *args: tape.copy())
    day, coin, row = learned_targets.daily_input(tmp_path, date, "BTC")
    assert (day, coin, row["minutes"], row["close"]) == (date, "BTC", 1440, 1.0)
    tape.loc[100, "ts"] = tape.loc[99, "ts"]
    with pytest.raises(ValueError, match="Incomplete minute series"):
        learned_targets.daily_input(tmp_path, date, "BTC")
