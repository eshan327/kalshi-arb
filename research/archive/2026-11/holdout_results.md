# Cross-asset holdout results

**No tested rule cleared the after-cost confirmation criteria.** The strongest-looking crypto result, XRP in the October selection sample, lost in all three subsequent November weeks. Gold's positive point estimate depended on the fee convention and had a daily uncertainty interval crossing zero. [Machine-readable scores and daily P&L](holdout_metrics.json)

All dollar amounts are simulated, sized at one contract per accepted entry. Rules and dates were committed before scoring. The November XRP tests use the same contracts and share their market exposure. The three-asset October panel selected XRP for confirmation. [Frozen protocols](holdout_protocol.md)

## BTC forward check

On November 26 UTC the frozen November 19 model had 84 eligible decisions, 11 signals and nine delayed entries within its original limit. It lost $1.559 using its whole-cent fee reserve and $1.508 using the published fee formula on those same entries. Its Brier score was 0.13145 versus 0.12602 for the midpoint. A lower score is better. The earlier seven-day holdout earned $2.233 on 52 entries, with a daily uncertainty interval crossing zero. [Original study](notes.md)

Two decisions were logged prospectively on November 26 ET. At 6:55 p.m. the model assigned 95.39% YES against a 95.85¢ midpoint. At 9:40 p.m. it assigned 82.28% against 85.50¢. Both fell short of the entry threshold and both settled YES. There were zero contracts, fees and P&L. The first decision belongs to the November 26 UTC history and must be counted only once. [Timestamped receipts](btc_forward_receipts.json)

## Underlying lead–lag and BTC settlement pricing

The first rule followed a move of at least 4 bp in the underlying when the binary midpoint had moved at most 1¢. The fast check uses BRTI and Kalshi quote snapshots on the recorder clock, with one second of entry latency. The minute check uses the official corresponding Perps bar and enters at the following binary bar close. Each rule exits across the spread and charges both taker fees.

| Untouched sample | Recorded or exported markets | Eligible markets | Signals | Priced round trips | Net | Net with 1¢ stress per leg |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| BTC, July 13–August 31, tick data | 3,373 | 3,364 | 632 | 433 | −$17.68 | −$26.34 |
| ETH, September 3–30, minute data | 2,656 | 2,655 | 69 | 43 | −$1.55 | −$2.41 |
| Gold, same period | 1,992 | 1,442 | 6 | 2 | −$0.12 | −$0.16 |
| Silver, same period | 1,957 | 1,412 | 27 | 16 | −$0.55 | −$0.87 |

BTC lost $6.03 before fees and $11.65 in fees across 41 recorded UTC days. Its mean daily net 95% bootstrap interval was −$0.592 to −$0.292. With two seconds of latency, 397 entries lost $17.11. The pooled minute test lost $2.216 on 61 round trips over 28 UTC days, with a mean daily interval of −$0.115 to −$0.046. All priced entries had exits. Limits missed 199 fast and 41 minute entries. The tick archive omits displayed size and has gaps in health telemetry. The minute bars omit depth and exact quote receipt times. [Pinned BTC recorder data](https://huggingface.co/datasets/narutowindy/kalshiBTC15min/tree/6c729b59f42e002fc8fe9dce2fe5abbda86a1d11) · [Kalshi fee schedule](https://kalshi.com/docs/kalshi-fee-schedule.pdf)

A separate rule projected BTC's settlement average from observed final-minute fixes 15 seconds before close. Across 14 recorded September days, 844 of 899 matched contracts had the required fixes, strike and fresh quote. None simultaneously cleared the 2 bp projected settlement margin and offered the indicated side for 95¢ or less. That is zero opportunities under the stated rule.

## Five-minute CF fair value

Price five minutes before settlement using the repo's existing CF model. Require 2¢ expected profit above the frozen one-contract fee reserve. Cap the order at the decision ask and check the next completed minute. The November 20–21 BTC comparison paired all 192 forecasts with quotes. Its 26 priced entries made $1.293, of which $1.316 came on the final decision day. The sign of this small sample motivated an independent multi-asset test.

| October 5–9 contract closes | Matched | Signals | Within limit | Net with fee reserve | Same entries at published fee |
| --- | ---: | ---: | ---: | ---: | ---: |
| ETH | 472 | 109 | 56 | −$2.617 | −$2.279 |
| SOL | 472 | 156 | 86 | −$4.164 | −$3.618 |
| XRP | 472 | 119 | 55 | +$3.764 | +$4.044 |
| Pooled | 1,416 | 384 | 197 | −$3.017 | −$1.853 |

The pooled result lost $4.987 with another cent of entry friction. On the separate October 13 ETH archive, ten of 23 signals had a fresh, size-bearing quote within limit one second after decision and lost $0.528 through actual settlement. Five signals fell in a recorder incident hour, seven exceeded the limit and one lacked a fresh quote. At 100 ms, 5 s and 60 s, net was −$0.550, −$0.444 and −$0.411. Displayed size establishes a price opportunity; actual queue priority and fill remain unknown. [Pinned ETH book and incidents](https://huggingface.co/datasets/KalshiEye/kalshi-order-book-sample/tree/8c58ad4660a8f81007df56837db9b7ab6c24a602)

## XRP model and execution confirmation

XRP was the profitable member of the October selection panel. Before inspecting the later XRP outcomes, we froze both the original CF rule and a pooled ridge-logistic alternative trained on 1,416 October ETH, SOL and XRP contracts. The alternative starts from the market log-odds and learns corrections for market confidence, CF disagreement and disagreement when the preceding quote barely moved. All four coefficients shrink toward zero. [Frozen coefficients](cf_residual_oct.json)

| November XRP closes, UTC | Eligible | Pure CF signals | Within limit | Net with reserve | Net at published fee |
| --- | ---: | ---: | ---: | ---: | ---: |
| Nov 1–7 | 664 | 166 | 66 | −$3.971 | −$3.669 |
| Nov 8–14 | 664 | 139 | 71 | −$3.571 | −$3.179 |
| Nov 15–21 | 664 | 119 | 56 | −$2.322 | −$2.014 |
| Total | 1,992 | 424 | 193 | −$9.864 | −$8.862 |

With one cent of additional friction per entry, pure CF lost $11.794. Its mean daily net 95% interval after stress was −$1.101 to −$0.046. The 21 contract-close days span 22 UTC decision dates because the midnight close has a decision on the preceding day. One diagnostic prices all 424 signals at the indicated ask with immediate full execution. Even under that assumption the fee-reserved result was −$7.673. Removing the limit and crossing the delayed ask on every signal gave −$10.684. Neither diagnostic was used to select a new trading rule.

| Forecast on the same 1,992 outcomes | Brier ↓ | Log loss ↓ | Fee-qualified signals |
| --- | ---: | ---: | ---: |
| Market midpoint | .116839 | .364957 | — |
| Pure CF | .117333 | .372232 | 424 |
| Fitted residual correction | .116989 | .365392 | 0 |

The fitted model avoided the losing trades. The midpoint still achieved the best predictive score, and the fitted model generated no tradable disagreement under the frozen cost threshold.

One prospective XRP observation followed the unchanged pure CF rule on November 26 at 9:55 p.m. ET. Fair value was 31.66%, the YES market was 25¢ bid and 26¢ ask, and the decision was recorded 1.13 seconds after the bar ended. The one-contract limit was 26¢. At the fixed one-minute check the REST ask was 11¢ with 249.93 contracts displayed. Independently replaying the sequence-checked WebSocket feed gave the same 11¢ ask with more than 224 contracts at request time. The contract settled NO at 10:00:05.924 p.m. ET. The simulated position lost 12¢ including the original 1¢ fee reserve (11.69¢ using the published fee). The decision and book check were separately committed before settlement. [Timestamped prospective XRP record](xrp_forward_receipt.jsonl)

## Pricing the metals settlement directly

Gold and silver resolve against a Pyth minute close. At five minutes to expiry, the model estimates the current Pyth price by subtracting the median Perps/Pyth basis from the Perps log price. It uses the last four published settlements and their same-time Perps prices. The forecast incorporates the remaining five minutes of EWMA variance and the measured dispersion of basis. Entries use the market's actual strike, rounding increment and inclusive comparison. The October 11 warm-up supplied historical anchors. No settlement from the contract being priced enters its forecast.

| October 12–25 closes | Eligible / exported | Signals | Within limit | Net | Midpoint / model Brier |
| --- | ---: | ---: | ---: | ---: | ---: |
| Gold | 842 / 894 | 333 | 180 | +$1.288 | .12228 / .12240 |
| Silver | 845 / 894 | 264 | 139 | −$3.369 | .12277 / .12423 |

The portfolio lost $2.081 on 319 entries with the original reserve. At the published fee on those entries, gold made $2.239 and silver lost $2.637, for a pooled loss of $0.399. On gold alone the reserve-based mean daily 95% interval was −$0.387 to +$0.621. An extra cent of entry cost on top of the reserve put gold at −$0.512 and the portfolio at −$5.271. The pooled daily net interval was −$1.159 to +$0.854. As a forecast diagnostic, using only the latest already published basis gave Brier scores of .12146 on gold and .12442 on silver. The single-anchor variant was specified as a forecast comparator. Its gold improvement would need a fresh execution test.

## Reproduction

Run from the repo root with production market data. DuckDB is isolated to the tick and depth replays. The model, study scripts and unit tests use the project's locked dependencies. Use a fresh destination for each exchange export. For long downloads with an existing Kalshi key, setting `KALSHI_SIGN_PUBLIC_READS=1` and running with `--env-file .env` uses authenticated read capacity on the official API. The public route hit its rate limit during this study.

```bash
export KALSHI_ENV=prod PYTHONPATH=src:research
uv run --with duckdb==1.4.3 research/archive/2026-11/tick_holdout.py output/leadlag --fetch
for asset in ETH GOLD SILVER; do
  uv run src/historical_data.py 15m "$asset" --skip-trades --start 2026-09-03T00:00:00Z --end 2026-10-01T00:00:00Z --output-dir "output/sept-$asset"
  uv run src/historical_data.py perps "KX${asset}PERP" --skip-trades --start 2026-09-03T00:00:00Z --end 2026-10-01T00:00:00Z --output-dir "output/sept-KX${asset}PERP"
done
uv run research/archive/2026-11/minute_holdout.py output/sept
```

For each CF period, export the official model observations with the existing CF history access and export the same contracts' bid/ask candles. The following example covers the ETH selection sample. Repeat it for SOL and XRP. For the November confirmation use week boundaries 01/08, 08/15 and 15/22 with a cap of 700 markets per week.

```bash
start=2026-10-05T00:00:00Z
end=2026-10-10T00:00:00Z
uv run --env-file .env src/backtest.py ETH --skip-trades --start-close "$start" --end-close "$end" --horizons 300 --max-markets 480 --output-dir output/oct-cf-ETH
uv run src/historical_data.py 15m ETH --skip-trades --start "$start" --end "$end" --output-dir output/oct-fair-quotes-ETH
uv run research/cf_disagreements.py output/oct-cf-ETH/observations.csv output/oct-fair-quotes-ETH --signals output/oct-cf-ETH/signals.csv
```

For the October 13 ETH book check, use contract closes from October 13 00:15 UTC through October 14 00:15 UTC (exclusive). Download the pinned release's ETH BBO and daily incidents partitions for October 13. Run the archived check via `PYTHONPATH=src uv run --with duckdb==1.4.3 research/archive/2026-11/quote_replay.py` followed by the generated signals CSV, matching market history, those two Parquet files and `--day 2026-10-13`. The XRP live check uses `uv run --env-file .env research/archive/2026-11/forward_cf.py XRP output/xrp-live.jsonl` with a fresh output filename. It waits for a warmed-up model and logs the decision before checking the delayed book or settlement.

For the metals pricing run, export both markets and their Perps as above with start October 11 and end October 26, UTC midnight. Use the shared prefix `output/oct-metal` and run `uv run research/metals_pricing.py output/oct-metal --first-close 2026-10-12T00:00:00Z`.

The fitted alternative uses the October observations and quotes from all three crypto markets. The fit command requires a fresh model path. Pass each November XRP weekly subset as a separate pair to score the frozen model and pure CF on identical rows.

```bash
uv run research/archive/2026-11/residual_pricing.py fit output/rebuilt-model.json \
  --pair output/oct-cf-ETH/observations.csv output/oct-fair-quotes-ETH \
  --pair output/oct-cf-SOL/observations.csv output/oct-fair-quotes-SOL \
  --pair output/oct-cf-XRP/observations.csv output/oct-fair-quotes-XRP
uv run research/archive/2026-11/residual_pricing.py score research/archive/2026-11/cf_residual_oct.json \
  --pair output/xrp-verified-cf-01/observations.csv output/xrp-verified-quotes-01 \
  --pair output/xrp-verified-cf-08/observations.csv output/xrp-verified-quotes-08 \
  --pair output/xrp-verified-cf-15/observations.csv output/xrp-verified-quotes-15
```
