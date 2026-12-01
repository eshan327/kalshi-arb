"""Public reference inputs omit private observations and hydrate only after digest checks."""

import gzip
import io
import json
from pathlib import Path
import sys
import zipfile

import pytest

RESEARCH = Path(__file__).resolve().parents[1] / "research"
sys.path.insert(0, str(RESEARCH))
import reference_data as ref


def test_published_seed_recipe_and_skew_proof_only_include_signal_closes():
    recipe = json.loads(gzip.decompress((RESEARCH / ref.RECIPE_NAME).read_bytes()))
    allowed = {"BTC", "ETH", "SOL", "XRP", "ADA", "LTC", "BCH", "LINK", "day"}
    assert len(recipe["rows"]) == 148
    assert all(set(row) == allowed for row in recipe["rows"])
    with zipfile.ZipFile(RESEARCH / "validation/skew.zip") as pack:
        subset = pack.read("first/close_inputs.json")
        rows = json.loads(subset)
        origin = json.loads(pack.read("first/source.json"))
        assert len(rows) == 29 and all(set(row) == allowed for row in rows)
        assert ref.sha(subset) == origin["released_closes_sha256"]
        original = json.loads(pack.read("first/decision.json"))
        assert original["inputs_sha256"] == origin["original_private_inputs_sha256"]


def test_public_portfolio_uses_separate_verified_local_reference():
    pq = pytest.importorskip("pyarrow.parquet")
    with zipfile.ZipFile(RESEARCH / "validation/crypto_perps.zip") as pack:
        table = pq.read_table(io.BytesIO(pack.read("underlying.parquet")))
        assert set(table.column_names) == {
            "BTC",
            "ETH",
            "SOL",
            "XRP",
            "ADA",
            "LTC",
            "BCH",
            "LINK",
            "day",
        }
        assert table.num_rows == 299


def test_fetch_rejects_missing_and_duplicate_complete_utc_dates(monkeypatch):
    def provide(response):
        monkeypatch.setattr(
            ref,
            "urlopen",
            lambda *a, **kw: io.BytesIO(json.dumps({"result": response}).encode()),
        )

    sample = [[0, 1, 2, 3, 4], [ref.DAY * 1000, 5, 6, 7, 8]]
    provide({"data": sample, "continuation": None})
    assert ref.fetch_daily(0, ref.DAY) == [[0, 4.0], [ref.DAY, 8.0]]
    for rows in [sample[:1], [sample[0], sample[0]]]:
        provide({"data": rows})
        with pytest.raises(ValueError, match="Incomplete or duplicate"):
            ref.fetch_daily(0, ref.DAY)
    provide({"data": sample, "continuation": 1})
    with pytest.raises(ValueError, match="partial"):
        ref.fetch_daily(0, ref.DAY)


def test_fails_closed_on_a_changed_source_or_sealed_seed(tmp_path, monkeypatch):
    research = tmp_path / "research"
    research.mkdir()
    monkeypatch.setattr(ref, "fetch_daily", lambda *a: [[0, 1.2345]])
    with pytest.raises(ValueError, match="298-row digest"):
        ref.hydrate(research)
    assert not (research / ref.SEED_NAME).exists()
    assert not (tmp_path / "output/reference-data/btc-daily.json").exists()
    (research / ref.SEED_NAME).write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="immutable registration"):
        ref.hydrate(research, seed_only=True)
    assert (research / ref.SEED_NAME).read_bytes() == b"corrupt"


def test_offline_sealed_gzip_reproduces_from_hydrated_source(tmp_path, monkeypatch):
    # CI downloads the complete source once; local jobs with the same cache run offline.
    cache = RESEARCH.parent / "output/reference-data/btc-daily.json"
    if not cache.exists():
        pytest.skip("This integration test requires the first-party reference cache")
    research = tmp_path / "research"
    research.mkdir()
    (research / ref.RECIPE_NAME).write_bytes((RESEARCH / ref.RECIPE_NAME).read_bytes())
    target = tmp_path / "private"
    target.mkdir()
    (target / cache.name).write_bytes(cache.read_bytes())
    monkeypatch.setattr(
        ref,
        "urlopen",
        lambda *a, **kw: pytest.fail("Offline hydrate attempted a network call"),
    )
    actual = ref.hydrate(research, target)
    assert len(actual) == 298
    assert ref.sha((research / ref.SEED_NAME).read_bytes()) == ref.SEED_FILE_SHA
    assert ref.hydrate(research, target) == actual
