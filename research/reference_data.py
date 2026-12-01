"""Reconstruct the sealed Perps reference inputs from Deribit's official public API.

Callers with applicable source-data rights can run python3 research/reference_data.py.
It keeps fetched observations in ignored local files. The public recipe carries
the Binance closes, Kalshi units and verification hashes only.
"""

import argparse
import fcntl
import gzip
import hashlib
import json
import math
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlencode
from urllib.request import Request, urlopen

HERE = Path(__file__).resolve().parent
ENDPOINT = "https://www.deribit.com/api/v2/public/get_volatility_index_data"
DAY = 86400
FIRST = 1769904000
LAST = 1795564800
REFERENCE_SHA = "91510f10c08015d30f8a3d80ea6a70d67767bf55f722615e8e99d4df50ebcfe0"
SEED_CONTENT_SHA = "1f09d7c9dd729d031227f6c0ccdd817abbf2cad3a726e767ff94dfa2635036d1"
SEED_FILE_SHA = "316c04d16ffe712fb9577b5b8d3311bacc4c9e2ec411c718ba0d78a7005913ef"
SEED_NAME = "semester_perps_seed.json.gz"
RECIPE_NAME = "reference_recipe.json.gz"


def canonical(data):
    return json.dumps(
        data, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def fetch_daily(first, last):
    query = urlencode(
        {
            "currency": "BTC",
            "resolution": "1D",
            "start_timestamp": first * 1000,
            "end_timestamp": (last + DAY) * 1000 - 1,
        }
    )
    req = Request(
        ENDPOINT + "?" + query,
        headers={"Accept": "application/json", "User-Agent": "apex-research/1"},
    )
    with urlopen(req, timeout=35) as response:
        result = json.load(response)["result"]
    if result.get("continuation"):
        raise ValueError("Deribit returned a partial daily history")
    rows = []
    for item in result["data"]:
        millis, value = item[0], float(item[4])
        if (
            not isinstance(millis, int)
            or millis % 1000
            or not math.isfinite(value)
            or value <= 0
        ):
            raise ValueError("Invalid official BTC volatility observation")
        if first <= millis // 1000 <= last:
            rows.append([millis // 1000, value])
    rows.sort()
    if [t for t, _ in rows] != list(range(first, last + DAY, DAY)):
        raise ValueError("Incomplete or duplicate official BTC volatility observations")
    return rows


def _atomic(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, prefix=".reference-", delete=False) as tmp:
        name = Path(tmp.name)
        try:
            tmp.write(payload)
            tmp.flush()
            os.fsync(tmp.fileno())
        except BaseException:
            name.unlink(missing_ok=True)
            raise
    try:
        os.replace(name, path)
    finally:
        name.unlink(missing_ok=True)


def _seed_bytes(recipe, rows):
    index = dict(rows)
    d = {**recipe, "rows": [{**r, "DVOL": index[r["day"]]} for r in recipe["rows"]]}
    raw = canonical(d)
    if sha(raw) != SEED_CONTENT_SHA:
        raise ValueError(
            "Reconstructed 148-row seed content differs from its sealed digest"
        )
    encoded = bytearray(gzip.compress(raw, compresslevel=9, mtime=0))
    # The archive initially used the Darwin gzip OS marker. The underlying
    # JSON and deflate stream are portable; preserve its registered header byte.
    encoded[9] = 0x13
    if sha(encoded) != SEED_FILE_SHA:
        raise ValueError("Reconstructed seed gzip differs from its sealed digest")
    return bytes(encoded)


def hydrate(research_dir=None, cache_dir=None, *, seed_only=False):
    """Verify the local series and seed, or fetch and rebuild the missing private inputs."""
    research_dir = Path(research_dir) if research_dir is not None else HERE
    cache_dir = (
        Path(cache_dir)
        if cache_dir is not None
        else research_dir.parent / "output" / "reference-data"
    )
    seed = research_dir / SEED_NAME
    if seed.exists() and sha(seed.read_bytes()) != SEED_FILE_SHA:
        raise ValueError(
            "Existing settlement-study seed differs from its immutable registration"
        )
    if seed_only and seed.exists():
        return {}
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache = cache_dir / "btc-daily.json"
    with (cache_dir / "hydrate.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if cache.exists() and sha(cache.read_bytes()) == REFERENCE_SHA:
            rows = json.loads(cache.read_bytes())
        else:
            rows = fetch_daily(FIRST, LAST)
            raw = canonical(rows)
            if sha(raw) != REFERENCE_SHA:
                raise ValueError(
                    "Official BTC volatility history differs from its registered 298-row digest"
                )
            _atomic(cache, raw)
        if not seed.exists():
            recipe = json.loads(
                gzip.decompress((research_dir / RECIPE_NAME).read_bytes())
            )
            _atomic(seed, _seed_bytes(recipe, rows))
    return dict(rows)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--seed",
        action="store_true",
        help="Verify or hydrate just the original study seed when possible",
    )
    args = p.parse_args()
    hydrate(seed_only=args.seed)
    print(
        "Verified original 148-row Perps reference seed"
        if args.seed
        else "Verified original 148-row Perps seed and 298 portfolio reference observations"
    )
