"""Summaries of the independent simulated accounts."""

from collections import defaultdict

from semester_calendar import STARTING_EQUITY


def summarize(days):
    equity = peak = STARTING_EQUITY
    drawdown = 0.0
    largest = None
    known = True
    for day, pnl in sorted(days.items()):
        if pnl is None:
            known = False
            continue
        if largest is None or pnl > largest[1]:
            largest = (day, pnl)
        equity += pnl
        peak = max(peak, equity)
        drawdown = max(drawdown, peak - equity)
    return {
        "daily": days,
        "max_drawdown_usd": drawdown if known else None,
        "best_day": largest,
        "net_usd": equity - STARTING_EQUITY if known else None,
    }


def portfolio_stats(perps, btc):
    out = {}
    for phase in ("development", "confirmation"):
        rows = [r for r in perps["daily"] if r["phase"] == phase]
        for model in perps["models"]:
            observations = [(r["date"], r["models"][model]) for r in rows]
            if not observations:
                continue
            result = summarize({d: m["pnl"] for d, m in observations})
            values = [m for _, m in observations]
            by_asset = defaultdict(float)
            unknown = set()
            for m in values:
                for symbol, amount in m["by_asset"].items():
                    if amount is None:
                        unknown.add(symbol)
                    else:
                        by_asset[symbol] += amount
            result.update(
                fees_usd=sum(m["fees"] for m in values),
                funding_usd=sum(m["funding"] for m in values),
                stress_usd=sum(m["stress_cost"] for m in values),
                traded_usd=sum(
                    abs(qty) * px for m in values for qty, px in m["fills"].values()
                ),
                filled_orders=sum(len(m["fills"]) for m in values),
                peak_gross_usd=max(
                    (m["gross"] for m in values if m["gross"] is not None), default=None
                ),
                contribution_usd={
                    c: None if c in unknown else v for c, v in by_asset.items()
                },
            )
            out[f"perps/{phase}/{model}"] = result
    for name, book in btc["books"].items():
        out[f"btc/{btc['phase']}/{name}"] = {
            **summarize(book["daily"]),
            "filled_orders": book["fills"],
            "pending": book["pending"],
        }
    return out


def money(amount):
    return (
        "unknown"
        if amount is None
        else ("−" if amount < 0 else "") + f"${abs(amount):,.2f}"
    )


def markdown(state):
    lines = [
        "# Apex paper trading report",
        "",
        "As of " + state["as_of_utc"],
        "",
        "## Historical replay",
        "",
        "| Rule | Stressed P&L | Executable benchmark | Difference |",
        "| --- | ---: | ---: | ---: |",
    ]
    historical = state["historical"]
    for name, label in (
        ("perps", "Perps trend and BTC volatility"),
        ("btc", "BTC external quote change"),
    ):
        pair = historical.get(name)
        if pair:
            lines.append(
                f"| {label} | {money(pair['net'])} | {money(pair['benchmark'])} | {money(pair['net'] - pair['benchmark'])} |"
            )
    for name, pair in state.get("extended_history", {}).items():
        lines.append(
            f"| {name} | {money(pair['net'])} | {money(pair['benchmark'])} | {money(pair['net'] - pair['benchmark'])} |"
        )
    nba = state["nba"]
    if nba:
        lines.extend(
            [
                "",
                (
                    f"NBA screen: {nba['qualifying_games']} qualifying games among {nba['games']}. "
                    f"{nba['eligible_pair_minutes']:,} paired minute observations."
                ),
            ]
        )
    lines.extend(
        [
            "",
            "## Prospective paper books",
            "",
            "| Book | Days | Stressed P&L | Max drawdown | Fills |",
            "| --- | ---: | ---: | ---: | ---: |",
        ]
    )
    for label, row in state["portfolio_stats"].items():
        days = len(row["daily"])
        net = money(row["net_usd"]) if days else "awaiting observations"
        dd = money(row["max_drawdown_usd"]) if days else "—"
        lines.append(f"| {label} | {days} | {net} | {dd} | {row['filled_orders']} |")
    if not state["perps"]["daily"]:
        lines.append("| Perps | 0 | awaiting observations | — | 0 |")
    if skew := state.get("skew"):
        if skew["latest_ledger"]:
            lines.extend(["", "BTC skew accounts through "+skew["latest_ledger"], "", "| Account | BTC lots | Net P&L |", "| --- | ---: | ---: |"])
            for label,account in skew["accounts"].items():
                lines.append(f"| {label} | {account['btc_lots']} | {money(account['pnl_usd'])} |")
        elif skew["latest_decision"]:
            lines.extend(
                [
                    "",
                    "BTC skew target recorded for "
                    + skew["latest_decision"]
                    + ". Awaiting execution.",
                ]
            )
    lines.extend(
        ["", "## Confirmation", "", "December 30, 2026 through February 23, 2027 UTC."]
    )
    lines.append("")
    for name, row in state["confirmation"]["candidates"].items():
        lower = (
            money(row["daily_lower_95_usd"])
            if row["daily_lower_95_usd"] is not None
            else "pending"
        )
        lines.append(
            f"- {name}: {row['status']}. {row['observed']}/{row['scheduled']} observed. "
            f"Incremental daily lower bound: {lower}."
        )
    winner = state["confirmation"]["winner"]
    lines.extend(
        [
            "",
            "Qualified paper strategy: " + (winner or "none"),
            "",
            (
                "The JSON report includes daily account values, funding, fees, asset contributions, "
                "missed windows, and the exact prospective selection decision."
            ),
        ]
    )
    return "\n".join(lines)


def equity_chart(source, dest):
    """Render the recorded portfolio and independently executable BTC control."""
    import json
    from datetime import UTC, datetime

    import matplotlib

    matplotlib.use("Agg")
    from matplotlib import dates as mdates
    from matplotlib import pyplot as plt

    data = json.loads(source.read_text())
    rows = data["daily"]
    dates = [datetime.fromtimestamp(row["arrival"], UTC) for row in rows]
    fig, (top, bottom) = plt.subplots(
        2, 1, figsize=(9, 5.6), sharex=True, gridspec_kw={"height_ratios": [3, 1]}
    )
    colors = {"primary": "#15635b", "btc": "#775185"}
    for name, label in (
        ("primary", "Trend + implied volatility"),
        ("btc", "Exposure-matched BTC"),
    ):
        pnl = [r["models"][name]["equity"] - STARTING_EQUITY for r in rows]
        top.plot(dates, pnl, color=colors[name], linewidth=2.1, label=label)
    diff = [
        r["models"]["primary"]["equity"] - r["models"]["btc"]["equity"] for r in rows
    ]
    bottom.plot(dates, diff, color="#245779", linewidth=1.7)
    bottom.fill_between(dates, diff, 0, color="#668ba4", alpha=0.13)
    for ax in (top, bottom):
        ax.grid(axis="y", alpha=0.20)
        ax.axhline(0, color="#586069", linewidth=0.7)
        ax.spines[["top", "right"]].set_visible(False)
        ax.tick_params(labelsize=9)
        ax.margins(x=0.02)
    top.set_ylabel("Cumulative P&L ($)")
    bottom.set_ylabel("Difference ($)")
    top.legend(loc="upper left", frameon=False, fontsize=9)
    top.set_title(
        "Kalshi Perps   |   November 2026 historical replay", loc="left", weight="bold"
    )
    bottom.xaxis.set_major_formatter(mdates.DateFormatter("%b %d", tz=UTC))
    fig.text(
        0.11,
        0.015,
        "$1,000 per book. Includes funding, modeled fees, execution stress and closing trades.",
        fontsize=8,
        color="#41484d",
    )
    fig.tight_layout(rect=(0, 0.04, 1, 1))
    fig.savefig(dest, dpi=170, facecolor="white")
    plt.close(fig)
