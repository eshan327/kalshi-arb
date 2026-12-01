# Apex Kalshi research

This project tests systematic strategies on Kalshi and records prospective paper orders. The Perps strategies and their benchmarks each start with $1,000. The binary studies simulate one contract per order. [Illustrated strategy guide](research/strategies.md)

| Strategy | Kalshi market | Historical result after costs |
| --- | --- | --- |
| BTC skew breadth | BTC Perp | +$233.58 over 153 days, July 1–November 30. BTC-only skew earned $170.10. Buying BTC at the same target size lost $166.51. Maximum drawdown was $99.38. |
| Crypto trend | Eight crypto Perps | +$235.16 over 149 days. BTC with the basket’s signed target exposure earned $210.41. Only one of nine lookbacks beat matched BTC. |
| Four-model return forecast | Eight crypto Perps | The version using daily public inputs earned $301.15 versus $318.20 for matched BTC at 00:01 UTC. |
| Cross-venue probability | BTC 15-minute contracts | The Polymarket quote-change model lost $11.43 on the November 23–30 paired sample. Its Kalshi-only control lost $11.03. |

Historical Perps fills use posted quotes and matching public trades. The prospective worker additionally requires observed depth. Statistical uncertainty and the other markets tested are in the [research results](research/semester_results.md).

```sh
./semester strategy             # rules and recorded targets
./semester model                # next target from the trained model
./semester paper                # run or resume the paper accounts
./semester report               # historical and prospective P&L
./semester verify               # independently replay local paper receipts
./semester research portfolio   # reproduce the 149-day Kalshi comparison
./semester research checks      # replay the model, parameter and market studies
```

Use Python 3.11+ and `uv`. For prospective CF Benchmarks observations, set the authorized Kalshi production market-data credentials shown in [.env.example](.env.example). The first Perps run downloads the historical volatility inputs from Deribit and verifies them against the registration. Licensed reference data stays local. The paper worker runs on macOS or Linux, writes to `output/semester/`, and records missed windows when the computer sleeps. [Kalshi API notes](docs/kalshi/README.md)

The [earlier studies](research/archive/2026-11/signal_universe_results.md) retain the original searches and controls. On a fresh checkout, run `python3 research/reference_data.py` once before the test suite. Run tests with `uv run --locked --with-requirements research/panel-requirements.txt pytest -q`.
