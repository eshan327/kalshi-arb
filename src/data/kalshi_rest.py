import time
from threading import Lock
from typing import Any
from urllib.parse import urlencode
from urllib.parse import urlparse

import requests

from core.config import API_BASE_URL, KALSHI_SIGN_PUBLIC_READS
from core.auth import get_api_auth_headers

HTTP_TIMEOUT_SEC = 10.0
PUBLIC_MIN_INTERVAL_SEC = 0.22
PUBLIC_MAX_RETRIES = 6

_public_lock = Lock()
_public_last_request_monotonic = 0.0
_public_session = requests.Session()


def _get_json(
    url: str, *, authenticated: bool = False, params: dict[str, Any] | None = None
) -> dict[str, Any]:
    """GET Kalshi data with conservative pacing and freshly signed, bounded retries for transient read failures."""
    global _public_last_request_monotonic
    endpoint = urlparse(url)
    if KALSHI_SIGN_PUBLIC_READS and not authenticated:
        official = {"external-api.kalshi.com", "external-api.demo.kalshi.co"}
        if (endpoint.scheme != "https" or endpoint.netloc not in official
                or not endpoint.path.startswith("/trade-api/v2/")):
            raise ValueError("Signed public reads require an official Kalshi API endpoint")
        authenticated = True
    for attempt in range(PUBLIC_MAX_RETRIES + 1):
        with _public_lock:
            now = time.monotonic()
            wait = PUBLIC_MIN_INTERVAL_SEC - (now - _public_last_request_monotonic)
            if wait > 0:
                time.sleep(wait)
            # ponytail: shared read pacing; split by exchange if throughput matters.
            headers = get_api_auth_headers("GET", endpoint.path) if authenticated else {}
            try:
                response = _public_session.get(
                    url, params=params, headers=headers, timeout=HTTP_TIMEOUT_SEC, allow_redirects=not authenticated
                )
            except (requests.Timeout, requests.ConnectionError):
                if attempt == PUBLIC_MAX_RETRIES:
                    raise
                response = None
            finally:
                _public_last_request_monotonic = time.monotonic()

        if response is not None and response.status_code not in {408, 429, 500, 502, 503, 504}:
            response.raise_for_status()
            if authenticated and 300 <= response.status_code < 400:
                raise ValueError("Unexpected redirect on a signed GET")
            return response.json()

        if attempt >= PUBLIC_MAX_RETRIES:
            response.raise_for_status()

        retry_after = response.headers.get("Retry-After") if response is not None else None
        try:
            delay = float(retry_after) if retry_after is not None else 0.0
        except ValueError:
            delay = 0.0
        if delay <= 0:
            delay = min(8.0, 0.5 * (2**attempt))
        time.sleep(delay)

    raise RuntimeError("unreachable")


def _signed_get(path: str, params: dict[str, Any]) -> dict[str, Any]:
    """Authenticated read-only request."""
    return _get_json(f"{API_BASE_URL}{path}", authenticated=True, params=params)


def _pages(path: str, key: str, params: dict[str, Any], fetch) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    cursor: str | None = params.get("cursor")
    seen: set[str] = set()
    while True:
        query = {"limit": 1000, **params}
        if cursor:
            query["cursor"] = cursor
        payload = fetch(path, query)
        page = payload[key]
        if not isinstance(page, list):
            raise ValueError(f"Invalid {key} response")
        rows.extend(page)
        next_cursor = payload.get("cursor")
        if not next_cursor:
            return rows
        if next_cursor == cursor or next_cursor in seen:
            raise RuntimeError(f"Repeated pagination cursor for {path}")
        seen.add(next_cursor)
        cursor = next_cursor


def _public_pages(path: str, key: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    return _pages(
        path, key, params,
        lambda route, query: _get_json(f"{API_BASE_URL}{route}?{urlencode(query)}"),
    )


def get_open_markets(series_ticker: str) -> list[dict[str, Any]]:
    """Fetch open markets for a series."""
    return _public_pages(
        "/markets",
        "markets",
        {"series_ticker": series_ticker, "status": "open"},
    )


def get_settled_markets(
    series_ticker: str,
    *,
    min_close_ts: float | None = None,
    archival_cutoff_ts: float | None = None,
) -> list[dict[str, Any]]:
    """
    Fetch the complete settled-market history across Kalshi's live and archive tiers.

    Kalshi partitions settled markets at a moving historical cutoff, so either endpoint
    by itself is incomplete. The live copy wins if a market appears in both.
    """
    recent_params: dict[str, Any] = {
        "series_ticker": series_ticker, "status": "settled"
    }
    if min_close_ts is not None:
        # Settlement cannot precede close, so this includes every eligible market.
        recent_params["min_settled_ts"] = int(min_close_ts) - 1
    recent = _public_pages(
        "/markets",
        "markets",
        recent_params,
    )
    archived = (
        [] if min_close_ts is not None and archival_cutoff_ts is not None
        and min_close_ts >= archival_cutoff_ts
        else _public_pages(
            "/historical/markets", "markets", {"series_ticker": series_ticker}
        )
    )

    return list({row["ticker"]: row for row in [*archived, *recent]}.values())


def get_historical_cutoff() -> dict[str, str]:
    """Each archived data type has its own moving cutoff."""
    return _get_json(f"{API_BASE_URL}/historical/cutoff")


def candle_close(candle: dict, side: str):
    """Read a dollar close from recent or archived Kalshi event-contract bars."""
    values = candle.get(side) or {}
    recent = values.get("close_dollars")
    return recent if recent is not None else values.get("close")


def get_market_candlesticks(
    series_ticker: str, ticker: str, *, start_ts: int, end_ts: int, archived: bool
) -> list[dict[str, Any]]:
    """Read actual one-minute market candles from the matching live/archive tier."""
    path = (f"/historical/markets/{ticker}/candlesticks" if archived
            else f"/series/{series_ticker}/markets/{ticker}/candlesticks")
    payload = _get_json(f"{API_BASE_URL}{path}", params={
        "start_ts": start_ts, "end_ts": end_ts, "period_interval": 1,
    })
    if payload.get("ticker") != ticker or not isinstance(payload.get("candlesticks"), list):
        raise ValueError(f"Invalid candlesticks for {ticker}")
    return payload["candlesticks"]


def get_batch_candlesticks(tickers: list[str], start_ts: int, end_ts: int) -> dict:
    """Read a live-tier batch. Kalshi may include post-close bars in a shared window."""
    payload = _get_json(f"{API_BASE_URL}/markets/candlesticks", params={
        "market_tickers": ",".join(tickers), "start_ts": start_ts,
        "end_ts": end_ts, "period_interval": 1,
    })
    groups = {row["market_ticker"]: row["candlesticks"] for row in payload["markets"]}
    if len(groups) != len(payload["markets"]) or groups.keys() != set(tickers):
        raise ValueError("Incomplete or unexpected Kalshi candle batch")
    return groups


def get_recent_index_values(index_id: str) -> list[dict]:
    return _signed_get(
        "/cfbenchmarks/values",
        {"id": index_id, "maxResolution": "PER_SECOND"},
    )["data"]["payload"]


def get_cfbenchmarks_history(
    index_id: str,
    *,
    timestamp: str,
    timespan: str = "HOUR",
) -> list[dict]:
    """Fetch one fixed CF Benchmarks historical window through Kalshi's passthrough.

    The CF /history/values endpoint returns the published historical ticks and does
    not expose the maxResolution selector used by the recent-values endpoints.
    """
    params: dict[str, Any] = {
        "id": index_id,
        "timespan": timespan,
        "timestamp": timestamp,
    }
    payload = _signed_get("/cfbenchmarks/history/values", params)
    rows = payload["data"]["payload"]
    if isinstance(rows, dict):
        rows = rows.get("values", rows.get("data", []))
    if not isinstance(rows, list):
        raise ValueError("Unexpected CF Benchmarks history payload")
    return rows


def get_market_trades(
    *,
    ticker: str,
    min_ts: int,
    max_ts: int,
    cutoff_ts: float | None = None,
) -> list[dict[str, Any]]:
    """Read the applicable tier(s), deduplicating at the moving boundary."""
    params = {
        "ticker": ticker,
        "min_ts": min_ts,
        "max_ts": max_ts,
        "is_block_trade": "false",
    }
    merged = {}
    if cutoff_ts is None or min_ts < cutoff_ts <= max_ts:
        paths = ("/historical/trades", "/markets/trades")
    elif max_ts < cutoff_ts:
        paths = ("/historical/trades",)
    else:
        paths = ("/markets/trades",)
    for path in paths:
        for trade in _public_pages(path, "trades", params):
            if trade["trade_id"] in merged and merged[trade["trade_id"]] != trade:
                raise ValueError(f"Conflicting public trade {trade['trade_id']}")
            merged[trade["trade_id"]] = trade
    return list(merged.values())
