"""Source as-of BTC observations for the frozen 15-minute study."""

import hashlib
import io
import json
import os
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import requests

REPO = "ithiria894/polymarket-l2-orderbook"
REV = "16f1ba8d8073d4eba275d75d71d81392d3e9e7c7"
GAMMA = "https://gamma-api.polymarket.com/events/slug/btc-updown-15m-"
HF = "https://huggingface.co"
DAY = 86400


def epoch(date):
    return int(datetime.fromisoformat(date).replace(tzinfo=UTC).timestamp())


def persist(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_text(json.dumps(data, allow_nan=False, sort_keys=True) + "\n")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def cached(path, fn):
    if not path.exists():
        persist(path, fn())
    return json.loads(path.read_text())


def request(url):
    for attempt in range(5):
        try:
            response = requests.get(url, timeout=(10, 55))
        except (requests.ConnectionError, requests.Timeout):
            if attempt == 4:
                raise
            time.sleep(min(15, 2**attempt))
            continue
        if response.status_code != 429 and response.status_code < 500:
            response.raise_for_status()
            return response
        if attempt == 4:
            response.raise_for_status()
        time.sleep(min(15, 2**attempt))


def instrument(open_ts):
    data = request(GAMMA + str(open_ts)).json()
    if data.get("slug") != f"btc-updown-15m-{open_ts}" or len(data["markets"]) != 1:
        return None
    m = data["markets"][0]
    rule = m["description"].lower()
    if (
        "chainlink" not in rule
        or "twap" not in rule
        or "btc-usd-twap-60s" not in rule
        or int(datetime.fromisoformat(m["endDate"]).timestamp()) != open_ts + 900
    ):
        return None
    tokens = dict(
        zip(json.loads(m["outcomes"]), json.loads(m["clobTokenIds"]), strict=True)
    )
    return {
        "up": tokens["Up"],
        "condition": m["conditionId"],
        "open": open_ts,
        "rule_hash": hashlib.sha256(rule.encode()).hexdigest(),
    }


def manifest():
    items = request(f"{HF}/api/datasets/{REPO}/revision/{REV}?blobs=true").json()[
        "siblings"
    ]
    return [
        {"path": i["rfilename"], "sha": i["lfs"]["sha256"]}
        for i in items
        if i["rfilename"].startswith("data/crypto_updown/books/")
    ]


def valid_book(bids, asks):
    usable = lambda levels: [float(x["price"]) for x in levels if float(x["size"]) > 0]
    b, a = usable(bids), usable(asks)
    if b and a and 0 < max(b) < min(a) < 1:
        return max(b), min(a)
    return None


def hour_books(root, shard, assets):
    # Only retain the latest received update per decision. Invalid latest books
    # supersede earlier valid ones. Source and receipt clocks are kept separately.
    import pyarrow as pa
    import pyarrow.compute as pc
    import pyarrow.parquet as pq

    def load():
        path = shard["path"]
        data = request(f"{HF}/datasets/{REPO}/resolve/{REV}/{path}").content
        if hashlib.sha256(data).hexdigest() != shard["sha"]:
            raise ValueError(f"Snapshot checksum error: {path}")
        tab = pq.read_table(io.BytesIO(data))
        sub = tab.filter(pc.is_in(tab["asset_id"], value_set=pa.array(list(assets))))
        result = {}
        for row in sub.to_pylist():
            m = assets[row["asset_id"]]
            opened = m["open"]
            if row["market"] != m["condition"]:
                continue
            observed = row["ev_ts"] / 1000
            received = row["recv_ts"]
            for offset in (570, 600):
                target = opened + offset
                if not (target - 5 <= received <= target and observed <= target):
                    continue
                key = str(target)
                rank = (received, row["source_rowid"])
                if key not in result or rank >= tuple(result[key]["rank"]):
                    result[key] = {
                        "rank": rank,
                        "observed": observed,
                        "recv": received,
                        "book": valid_book(row["bids"], row["asks"])
                        if target - observed <= 5
                        else None,
                        "open": opened,
                        "source": path,
                    }
        return result

    path = (
        root
        / "cache"
        / "books-30s"
        / (shard["path"].split("/")[-2] + "-" + Path(shard["path"]).stem + ".json")
    )
    return cached(path, load)


def reference(hour, root):
    from backtesting.cf import _iso_hour, normalize_cf_history
    from data.kalshi_rest import get_cfbenchmarks_history
    from pricing.vol_estimator import realized_vol_from_price_points

    def load():
        rows = normalize_cf_history(
            get_cfbenchmarks_history("BRTI", timestamp=_iso_hour(hour))
        )
        ticks = [(int(r["ts"]), r["price"]) for r in rows if r["ts"].is_integer()]
        prices = dict(ticks)
        out = {}
        for minute in (10, 25, 40, 55):
            t = hour + minute * 60
            cutoff = t - 2
            if cutoff not in prices:
                continue
            sigma = realized_vol_from_price_points(ticks, now_ts=cutoff)
            if sigma is not None:
                out[str(t)] = [prices[cutoff], sigma]
        return out

    return cached(root / "cache" / "cf" / f"{hour}.json", load)


def collect(root):
    """Fetch only snapshot partitions. Keep compact derived inputs locally."""
    from core.config import KALSHI_ENV

    if KALSHI_ENV != "prod":
        raise ValueError(
            "Source-data refresh requires production read-only market data"
        )
    shards = cached(root / "cache" / "manifest.json", manifest)
    hours = sorted(
        {
            epoch(x["path"].split("/")[-2]) + 3600 * int(Path(x["path"]).stem[:2])
            for x in shards
        }
    )
    opens = [h + i * 900 for h in hours for i in range(4)]

    def market(o):
        return cached(root / "cache" / "markets" / f"{o}.json", lambda: instrument(o))

    with ThreadPoolExecutor(5) as pool:
        metas = [m for m in pool.map(market, opens) if m]
    assets = {m["up"]: m for m in metas}
    agg = {}
    with ThreadPoolExecutor(3) as pool:
        for values in pool.map(lambda s: hour_books(root, s, assets), shards):
            for k, row in values.items():
                if k not in agg or tuple(row["rank"]) >= tuple(agg[k]["rank"]):
                    agg[k] = row
    cf = {}
    for h in hours:
        cf.update(reference(h, root))
    return agg, cf, [*assets.values()]


def historical_panel(root, panel):
    import pyarrow.parquet as pq

    from pricing.asian_pricer import prob_levy_tw_binary

    books, cf, metas = collect(root)
    terms = {
        x["open_ts"]: x
        for x in pq.read_table(panel / "terms" / "BTC.parquet").to_pylist()
    }
    quotes = {}
    for day in range(16, 23):
        path = panel / "official" / f"2026-11-{day:02d}.parquet"
        fields = ["ticker", "end_period_ts", "yes_ask", "yes_bid"]
        for r in pq.read_table(
            path, columns=fields, filters=[("coin", "=", "BTC")]
        ).to_pylist():
            if (
                r["yes_bid"] is not None
                and r["yes_ask"] is not None
                and 0 < r["yes_bid"] < r["yes_ask"] < 1
            ):
                quotes[(r["ticker"], r["end_period_ts"])] = [r["yes_bid"], r["yes_ask"]]
    result = []
    for m in metas:
        op = m["open"]
        t = op + 600
        term = terms.get(op)
        if (
            not term
            or term["close_ts"] != op + 900
            or term["result"] not in ("yes", "no")
        ):
            continue
        ticker = term["ticker"]
        row = {
            "open": op,
            "decision": t,
            "ticker": ticker,
            "settled": term["settled_ts"],
            "outcome": int(term["result"] == "yes"),
            "pm": books.get(str(t)),
            "prior_pm": books.get(str(t - 30)),
            "book": quotes.get((ticker, t)),
            "prior_book": quotes.get((ticker, t - 60)),
            "arrival": quotes.get((ticker, t + 60)),
            "strike": term["floor_strike"],
            "cf": None,
            "rule_hash": m["rule_hash"],
        }
        if str(t) in cf and row["strike"] is not None:
            s, vol = cf[str(t)]
            row["cf"] = prob_levy_tw_binary(s, row["strike"] - 0.005, vol, 302).p_model
        result.append(row)
    return result
