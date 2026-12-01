"""Falsify ordinary-settlement winner/spread dominance on 30 preselected NBA games.

PYTHONPATH=src:research KALSHI_ENV=prod python -m semester_nba
The output is a minute-close opportunity screen. These quotes have no depth.
"""

import argparse
import hashlib
import json
from datetime import datetime
from decimal import ROUND_CEILING, Decimal
from pathlib import Path
from tempfile import NamedTemporaryFile

from core.config import API_BASE_URL, KALSHI_ENV
from data.kalshi_rest import _get_json, _pages, candle_close, get_market_candlesticks

WIN = "KXNBAGAME"
SPREAD = "KXNBASPREAD"
FIRST = "2026-11-20T05:00:00Z"  # Midnight ET following the excluded NYK/MIN diagnostic.
COUNT = 30
ONE = Decimal(1)
CENT = Decimal("0.01")
CENTICENT = Decimal("0.0001")
STRESS = 2 * CENT


def epoch(iso):
    return datetime.fromisoformat(iso).timestamp()


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile("w", dir=path.parent, delete=False) as f:
        json.dump(data, f, sort_keys=True, allow_nan=False, separators=(",", ":"))
        f.write("\n")
    Path(f.name).replace(path)


def cached(path, fetch, *args):
    if not path.exists():
        save(path, fetch(*args))
    return json.loads(path.read_text())


def get(path, **params):
    if KALSHI_ENV != "prod":
        raise ValueError("NBA history requires KALSHI_ENV=prod")
    return _get_json(API_BASE_URL + path, params=params)


def schedule():
    cursor = None
    seen = set()
    games = {}
    while True:
        query = {
            "series_ticker": WIN,
            "min_close_ts": int(epoch(FIRST)),
            "limit": 200,
            "with_milestones": "true",
        }
        if cursor:
            query["cursor"] = cursor
        page = get("/events", **query)
        for m in page["milestones"]:
            if m["type"] != "basketball_game" or epoch(m["start_date"]) < epoch(FIRST):
                continue
            linked = m["related_event_tickers"]
            wins = [s for s in linked if s.startswith(WIN + "-")]
            spreads = [s for s in linked if s.startswith(SPREAD + "-")]
            if len(wins) != 1:
                continue
            game = {
                "milestone": m["id"],
                "start": m["start_date"],
                "win": wins[0],
                "spread": spreads[0] if len(spreads) == 1 else None,
            }
            if games.setdefault(wins[0], game) != game:
                raise ValueError("Conflicting milestone for " + wins[0])
        cursor = page.get("cursor")
        if not cursor:
            break
        if cursor in seen:
            raise ValueError("Repeated event cursor")
        seen.add(cursor)
    chosen = sorted(games.values(), key=lambda g: (g["start"], g["win"]))[:COUNT]
    if len(chosen) != COUNT:
        raise ValueError("Insufficient NBA schedule coverage")
    return chosen


def event_terms(ticker):
    e = get("/events/" + ticker, with_nested_markets="true")["event"]
    if (
        e["event_ticker"] != ticker
        or e["product_metadata"].get("competition") != "Pro Basketball (M)"
    ):
        raise ValueError("Unexpected league/event " + ticker)
    if not e["markets"]:
        e["markets"] = _pages(
            "/historical/markets",
            "markets",
            {"event_ticker": ticker},
            lambda p, q: get(p, **q),
        )
    return e


def match_pairs(winner, spreads, start):
    """Use exact official predicates, game string, team UUID, and strikes opened before tip."""
    pairs = []
    for w in winner["markets"]:
        team = w["yes_sub_title"]
        uid = (w.get("custom_strike") or {}).get("basketball_team")
        prefix = f"If {team} wins the "
        suffix = ", then the market resolves to Yes."
        rule = w["rules_primary"]
        if (
            not uid
            or not rule.startswith(prefix)
            or not rule.endswith(suffix)
            or w["event_ticker"] != winner["event_ticker"]
            or epoch(w["open_time"]) > start
        ):
            continue
        game = rule[len(prefix) : -len(suffix)]
        if " Pro Basketball game originally scheduled for " not in game:
            continue
        matched = []
        for s in spreads["markets"]:
            if (
                s["event_ticker"] != spreads["event_ticker"]
                or (s.get("custom_strike") or {}).get("basketball_team") != uid
                or s.get("strike_type") != "greater"
                or s.get("floor_strike") is None
                or epoch(s["open_time"]) > start
            ):
                continue
            k = Decimal(str(s["floor_strike"]))
            if k <= 0 or k % ONE != Decimal("0.5"):
                continue
            if (
                s["rules_primary"]
                == f"If {team} wins by more than {k} points in the {game}{suffix}"
            ):
                matched.append((k, s["ticker"], s))
        if matched:
            k, _, s = min(matched, key=lambda row: row[:2])
            pairs.append(
                {
                    "team": uid,
                    "win": w["ticker"],
                    "spread": s["ticker"],
                    "strike": str(k),
                    "close": min(epoch(w["close_time"]), epoch(s["close_time"])),
                    "win_close": w["close_time"],
                    "spread_close": s["close_time"],
                }
            )
    if len({p["team"] for p in pairs}) != len(pairs):
        raise ValueError("Ambiguous winner markets")
    return pairs


def fees(price):
    """One contract per leg. Round fee plus position cost as specified by Kalshi."""
    raw_fee = Decimal("0.07") * price * (1 - price)
    return (price + raw_fee).quantize(CENTICENT, rounding=ROUND_CEILING) - price


def quotes(bars):
    out = {}
    for b in bars:
        t = b["end_period_ts"]
        if t in out:
            raise ValueError("Duplicate minute")
        bid, ask = (candle_close(b, side) for side in ("yes_bid", "yes_ask"))
        if bid is not None and ask is not None:
            bid, ask = Decimal(str(bid)), Decimal(str(ask))
            if 0 <= bid <= ask <= 1:
                out[t] = bid, ask
    return out


def screen_pair(pair, winner_bars, spread_bars, start):
    w, s = quotes(winner_bars), quotes(spread_bars)
    valid = gross_positive = fee_positive = positives = 0
    best = best_gross = first = None
    for t in sorted(w.keys() & s.keys()):
        if not start + 60 <= t < pair["close"]:
            continue
        a, b = w[t][1], ONE - s[t][0]
        if not (0 < a < 1 and 0 < b < 1):
            continue
        gross = ONE - a - b
        after_fees = gross - fees(a) - fees(b)
        margin = after_fees - STRESS
        valid += 1
        gross_positive += gross > 0
        fee_positive += after_fees > 0
        best_gross = max(best_gross, gross) if best_gross is not None else gross
        best = max(best, margin) if best is not None else margin
        if margin > 0:
            positives += 1
            if first is None:
                first = {
                    "ts": t,
                    "winner_yes_ask": str(a),
                    "spread_no_ask": str(b),
                    "margin_usd": str(margin),
                    "winner": pair["win"],
                    "spread": pair["spread"],
                }
    return {
        "minutes": valid,
        "gross_positive": gross_positive,
        "post_fee_positive": fee_positive,
        "net_positive": positives,
        "best_gross_floor_usd": str(best_gross) if best_gross is not None else None,
        "best_net_floor_usd": str(best) if best is not None else None,
        "first": first,
    }


def verify_fees(root, series, game_start, game_end, event):
    """The historical pilot only supports regular 1x quadratic series without event overrides."""
    current, changes = cached(
        root / (series + "-fees.json"),
        lambda: [
            get("/series/" + series)["series"],
            get("/series/fee_changes", series_ticker=series, show_historical="true")[
                "series_fee_change_arr"
            ],
        ],
    )
    rows = sorted(changes, key=lambda row: epoch(row["scheduled_ts"]))
    past = [row for row in rows if epoch(row["scheduled_ts"]) <= game_start]
    if any(game_start < epoch(row["scheduled_ts"]) < game_end for row in rows):
        raise ValueError("Fee change during game")
    if not past and any(epoch(row["scheduled_ts"]) >= game_end for row in rows):
        raise ValueError("Unverified historical fee schedule")
    terms = past[-1] if past else current
    if (
        terms["fee_type"] not in {"quadratic", "quadratic_with_maker_fees"}
        or terms["fee_multiplier"] != 1
    ):
        raise ValueError("Unsupported series fee schedule")
    fees_log = cached(
        root / (event["event_ticker"] + "-fee-changes.json"),
        lambda: _pages(
            "/events/fee_changes",
            "event_fee_changes",
            {"event_ticker": event["event_ticker"]},
            lambda p, q: get(p, **q),
        ),
    )
    if any(m.get("fee_waiver_expiration_time") for m in event["markets"]):
        raise ValueError("Individual fee waiver needs independent review")
    if (
        fees_log
        or event.get("fee_multiplier_override") is not None
        or event.get("fee_type_override") is not None
    ):
        raise ValueError("Event fee override needs independent review")


def run(root):
    schedule_path = root / "schedule.json"
    games = cached(schedule_path, schedule)
    cutoff = None  # Only network misses need the current archive boundary.

    def load_bars(series, ticker, start, end, close):
        nonlocal cutoff
        if cutoff is None:
            cutoff = epoch(get("/historical/cutoff")["market_settled_ts"])
        return get_market_candlesticks(
            series,
            ticker,
            start_ts=int(start),
            end_ts=int(end),
            archived=epoch(close) < cutoff,
        )

    rows = []
    for g in games:
        start = epoch(g["start"])
        results = []
        if g["spread"]:
            events = [
                cached(root / "terms" / (g[k] + ".json"), event_terms, g[k])
                for k in ("win", "spread")
            ]
            pairs = match_pairs(*events, start)
            for e in events:
                verify_fees(
                    root / "fees", e["series_ticker"], start, start + 6 * 3600, e
                )
            for p in pairs:
                bars = []
                for key, series in (("win", WIN), ("spread", SPREAD)):
                    ticker = p[key]

                    bars.append(
                        cached(
                            root / "candles" / (ticker + ".json"),
                            load_bars,
                            series,
                            ticker,
                            start,
                            p["close"],
                            p[key + "_close"],
                        )
                    )
                results.append({**p, **screen_pair(p, *bars, start)})
        candidates = [r["first"] for r in results if r["first"]]
        first = (
            min(
                candidates,
                key=lambda x: (x["ts"], -Decimal(x["margin_usd"]), x["winner"]),
            )
            if candidates
            else None
        )
        rows.append({**g, "pairs": results, "first": first})
    pairs = [p for row in rows for p in row["pairs"]]
    qualifying = sum(r["first"] is not None for r in rows)
    coverage = sum(any(p["minutes"] for p in r["pairs"]) for r in rows)
    covered_pairs = sum(p["minutes"] > 0 for p in pairs)
    summary = {
        "status": "insufficient_coverage"
        if coverage != COUNT or covered_pairs != 2 * COUNT
        else "forward_capture_warranted"
        if qualifying
        else "no_go",
        "games": len(rows),
        "covered_games": coverage,
        "covered_team_pairs": covered_pairs,
        "eligible_pair_minutes": sum(p["minutes"] for p in pairs),
        "gross_positive_pair_minutes": sum(p["gross_positive"] for p in pairs),
        "post_fee_positive_pair_minutes": sum(p["post_fee_positive"] for p in pairs),
        "net_positive_pair_minutes": sum(p["net_positive"] for p in pairs),
        "best_gross_floor_usd": max(
            (p["best_gross_floor_usd"] for p in pairs if p["minutes"]),
            key=Decimal,
            default=None,
        ),
        "best_stressed_floor_usd": max(
            (p["best_net_floor_usd"] for p in pairs if p["minutes"]),
            key=Decimal,
            default=None,
        ),
        "qualifying_games": qualifying,
        "first_candidates": [r["first"] for r in rows if r["first"]],
        "prospective_fills": 0,
        "realized_pnl_usd": None,
        "schedule_sha256": hashlib.sha256(schedule_path.read_bytes()).hexdigest(),
        "unit": "one contract per leg",
        "fee": "7% quadratic; round position cost plus fee up to $0.0001 per leg",
        "stress_usd_per_pair": str(STRESS),
        "from": rows[0]["start"],
        "through": rows[-1]["start"],
    }
    save(root / "games.json", rows)
    summary["games_sha256"] = hashlib.sha256(
        (root / "games.json").read_bytes()
    ).hexdigest()
    save(root / "summary.json", summary)
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path("output/semester/nba"))
    print(json.dumps(run(parser.parse_args().cache), indent=2))
