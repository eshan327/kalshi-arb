# Kalshi signal research · November 26, 2026

**The frozen BTC rule failed its November 26 check.** It earned an estimated $2.23 on 52 one-contract entries in its initial November holdout. The next complete UTC day lost $1.56 on nine entries with the original fee reserve, or $1.51 at the published default rate. The two prospectively logged decisions both abstained. See the [cross-asset confirmation report](holdout_results.md) and [live decision receipts](btc_forward_receipts.json). The strongest challenge to the result is coefficient stability. Carrying the October fit through November produced a loss on 135 entries. All P&L below is simulated.

## The candidate

Five minutes before a contract closes, take the completed minute's YES bid/ask midpoint. Adjust it by the average historical YES outcome minus midpoint in its probability decile and six-hour UTC block, shrunk toward zero with 50 observations of weight. Add a fitted fraction of the gap between the Perps-implied probability and that midpoint. This uses one observation per contract and the actual Kalshi settlement label.

The Perps estimate uses the change in the underlying Perps midpoint since the binary opened, scaled by five minutes of volatility. Estimate variance from 60 consecutive one-minute returns with EWMA decay 0.94. A gap in the input window drops the observation. This is a proxy for underlying movement. The official crypto pricer separately models CF's final-minute average, and the metals settle on Pyth.

Choose the better of YES and NO at the quoted ask. Require estimated edge of at least 2¢ **after** the one-contract taker fee. Size is one contract, limit is the observed ask on that side, and the exit is settlement. Report abstentions, unmarketable limits and missing entry quotes. Historical candles assume the signal becomes available one second after the bar closes. The forward runner records when both REST responses actually arrive.

## Prediction results

The November export covers 5,508 settled BTC, gold and silver contracts and 82,620 prediction candles. Perps coverage was 34,212 BTC, 34,185 gold and 33,845 silver minute bars out of 34,560 clock minutes per instrument. Coverage includes scheduled closures. Requiring continuous inputs left 2,263, 1,597 and 1,578 paired contracts respectively. Training uses labels settled strictly before the split. Later-period membership uses decision time. Crossing contracts are excluded.

| Asset and evaluation period, UTC | Fit cutoff | Eligible | Signals | Within limit at next minute | Net, 1 contract | Midpoint / model Brier ↓ |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| BTC, Oct 19–26 | Oct 19 | 755 | 91 | 50 | +$0.94 | .12580 / .12587 |
| BTC, Nov 19–25 | Nov 19 | 659 | 85 | 52 | +$2.23 | .12710 / .12548 |
| Gold, Nov 19–25 | Nov 19 | 442 | 32 | 20 | −$3.29 | .13201 / .13281 |
| Silver, Nov 19–25 | Nov 19 | 442 | 30 | 17 | −$2.54 | .12119 / .12248 |
| BTC, Nov 26 complete UTC day | Nov 19, unchanged | 84 | 11 | 9 | −$1.56 | .12602 / .13145 |
| BTC, Nov 2–25 | Oct 19, unchanged | 2,263 | 255 | 135 | −$1.84 | .12624 / .12703 |

The final row overlaps the November study and tests how the old parameters travel. The October fit assigned zero weight to Perps disagreement. Its gains therefore offer evidence about calibration only. The November BTC fit assigned 0.2025 weight. Its seven-day mean daily net was $0.32, with a day-resampled 95% interval of −$0.16 to +$0.84. Seven days offer limited information about tail losses. The last three days of that holdout all lost money.

The delayed candle figures are a price screen. They assume one contract available when the next quoted ask meets the original limit. A minute close supplies no queue position or executable size. Each side includes spread and a conservative whole-cent reserve for the quadratic taker fee using multiplier one. The published July schedule rounds fee plus position cost to a centicent. At that precision the same nine November 26 entries still lost $1.508. The series metadata returned quadratic fees with multiplier one for all three series on November 26. [Kalshi fee schedule](https://kalshi.com/docs/kalshi-fee-schedule.pdf) · [Candle fields](https://docs.kalshi.com/api-reference/market/get-market-candlesticks)

## Independent execution and microstructure checks

The October 25 Kalshi Eye BTC sample overlaps the October signals. Join each order to the last best bid and offer **received by** its arrival. Require an uncrossed quote at most two seconds old, at least one contract of displayed size and a price within the limit. Exclude the entire hour flagged by the recorder. Of 14 signals, 10 qualified at 100 ms after decision, netting $0.78 after fees. The same signals gave $0.85 at one second, $1.20 at five seconds and $0.78 at 60 seconds. These are four views of the same day. [Pinned Kalshi Eye research sample, CC BY-NC 4.0](https://huggingface.co/datasets/KalshiEye/kalshi-order-book-sample/tree/8c58ad4660a8f81007df56837db9b7ab6c24a602)

Across 93 BTC contracts in that recording, sign trades by near-quote pressure, its change at unchanged quotes, the same pressure sign five seconds apart, net aggressive volume, or the five-second Kraken midpoint return. Enter one second later and cross out at 5, 15 or 30 seconds. All 15 feature/horizon combinations lost money after spreads and fees. At 15 seconds, signed flow lost 4.07¢ per round trip and pressure lost 4.04¢. A passive variant joined the pressure-side best quote for five seconds, credited exact-price prints only after they consumed the initial displayed queue, and crossed out at 15 seconds. Even assuming zero maker fee, its 1,323 estimated fills from 4,908 eligible attempts lost 1.93¢ per fill. These estimates condition on valid exit quotes and size. Hidden liquidity, cancellations and market impact remain unobserved.

Fresh receipt-time captures added ten minutes of BTC and five minutes each of gold and silver, with 51,820, 3,064 and 797 trade messages respectively. Gold and silver also delivered 299 and 300 official Pyth messages. In gold, following five seconds of signed volume predicted a favorable 1.02¢ midpoint move over 15 seconds and still lost 3.02¢ per completed round trip. The apparently profitable 30-second BTC pressure result in one contract (17 observations) reversed on the full-day recording. The full-day archive uses Kraken for the external price. The local captures use CF or Pyth. [Pyth live feed](https://docs.kalshi.com/websockets/pyth-value) · [CF value feed](https://docs.kalshi.com/websockets/cfbenchmarks-value)

## Volatility forecasts

Using nonoverlapping 15-minute targets, compare the next 15 one-minute squared log returns with the variance forecast from the preceding 60 returns. EWMA (0.94) improved training QLIKE for all three instruments. On the November holdout, EWMA minus equal-weight QLIKE was +0.0316 on BTC (659 windows), −0.0195 on gold (659) and +0.1448 on silver (596). Lower loss is better. Only gold retained its training improvement.

## Perps economics

Fade a metal premium of at least five basis points between the Perps midpoint at binary close and the official Pyth settlement price in contract units. Wait for settlement publication and the next minute boundary to enter, hold five minutes, and cross the spread twice. Exclude settlements delayed four minutes or more. At an assumed five basis points of taker fees per side, gold averaged **−10.53 bp** on 291 holdout entries and silver **−11.03 bp** on 105. Both were negative before fees.

A separate carry rule takes the receiving side of the last published nonzero funding rate one minute after publication and exits one minute after the next scheduled funding. It earns or pays the **next** realized funding. Holdout net returns averaged −232.2 bp for BTC (5 entries), +103.7 bp for gold (6) and +390.2 bp for silver (4). Funding itself contributed only +0.10, +4.67 and +3.75 bp respectively. Directional exposure dominated. These are unhedged, per-position returns before margin or liquidation effects. [Kalshi historical funding](https://docs.kalshi.com/margin-rest/funding/get-historical-funding-rates)

## Reproducing the studies

From the repo root, use new output directories on each run. These commands use public REST data.

```bash
export KALSHI_ENV=prod
start=2026-11-02T00:00:00Z
end=2026-11-26T00:00:00Z
split=2026-11-19T00:00:00Z
for asset in BTC GOLD SILVER; do
  perp="KX${asset}PERP"
  uv run src/historical_data.py 15m "$asset" --skip-trades --start "$start" --end "$end" --output-dir "output/nov-$asset"
  uv run src/historical_data.py perps "$perp" --skip-trades --start "$start" --end "$end" --output-dir "output/nov-$perp"
  uv run src/research_signals.py --history "output/nov-$asset" --perps "output/nov-$perp" --holdout-start "$split" --output-dir "output/study-$asset"
  uv run src/research_perps.py --history "output/nov-$asset" --perps "output/nov-$perp" --holdout-start "$split" --fee-bps 5
done
```

For October use BTC only, start October 1, end October 27 (exclusive), split October 19 at midnight UTC, and give the output paths an `oct-` prefix. For the November 26 frozen check, export November 25 22:00 through November 27 00:15 UTC (exclusive close boundary), then pass `--model research/archive/2026-11/btc_nov19.json --holdout-start 2026-11-26T00:00:00Z` to the study. Use `model.json` from an earlier run to repeat the stability check.

To reproduce the archive results, download the five files from the pinned sample's `kalshieye-data/{table}/date=2026-10-25/` partitions. Use the BTC series for books and trades, BTC asset for spot, and the daily incident file. Verify against the release's `SHA256SUMS` and name them `output/oct25-{table}.parquet` where table is `bbo`, `incidents`, `book_snap_1s`, `trades` or `spot`. DuckDB is an optional research dependency.

```bash
PYTHONPATH=src uv run --with duckdb==1.4.3 research/archive/2026-11/quote_replay.py --history output/oct-BTC --signals output/oct-study-BTC/holdout_signals.csv --day 2026-10-25 --bbo output/oct25-bbo.parquet --incidents output/oct25-incidents.parquet
PYTHONPATH=src uv run --with duckdb==1.4.3 research/archive/2026-11/archive_markouts.py output/oct25 output/oct-BTC
uv run --env-file .env src/main.py GOLD --duration-seconds 300 --capture-path .runtime/new-gold.jsonl
uv run src/research_markouts.py GOLD .runtime/new-gold.jsonl
KALSHI_ENV=prod uv run src/forward_signal.py research/archive/2026-11/btc_nov19.json
```

The final command waits for one BTC decision, logs the actual observation time, and checks displayed size after a signal. It needs only public reads. Archive the JSON for every scheduled observation, including abstentions and late data. Keep model parameters, sizing and fees fixed over a new block of market days. Compare signals at actual receipt times with the recorded depth and subsequent official settlements. A positive result spread across independent days with uncertainty above zero would justify a longer paper trial.

The study CSVs load directly into `src/taker_backtest.py` with a matching full book capture. The original external simulator adapter is archived at Git revision `6f96907`. Its historical loader was unimplemented at the tested revision. [Simulator source](https://github.com/apexfund/OneShot/blob/141f6a473c17acf88f9a498a2232b7550916b161/src/kalshi/data/replay.py)
