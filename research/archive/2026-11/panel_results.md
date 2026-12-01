# Cross-asset Kalshi research · November 26, 2026

**The selected strategy earned 0.23¢ per entry after fees on the sealed test. An extra 1¢ per entry erased the profit in all five assets.** A check against actual exchange transactions also lost money under that stress. Keep this rule as a paper benchmark. The previous BTC forward test lost $1.51 after scheduled fees on nine historical entries, and neither of its two prospectively recorded decisions qualified. [BTC and earlier hypotheses](holdout_results.md) · [Frozen specification](panel_protocol.md) · [Full scores](panel_metrics.json) · [All 365 signals, prices and payouts](panel_holdout_trades.csv)

## From validation to unseen trading results

The November primary universe was DOGE, HYPE, NEAR, ZEC and copper. Their trading outcomes had been reserved from earlier studies. September and October supplied three expanding validation periods. Every fit used settlement labels published before its cutoff. The primary rule was selected on its weakest validation period after an extra cent per executed leg, subject to at least 20 entries in each period. The November rule and fitted probability adjustments were committed in `0f68b86` before the holdout was opened. Other November contracts provide a transfer check on the same calendar.

| Period or execution check | Entries | After fees | With 1¢ extra per entry |
| --- | ---: | ---: | ---: |
| September 1–15 validation | 81 | +$4.04 | +$3.23 |
| September 16–30 validation | 406 | +$6.48 | +$2.42 |
| October validation | 542 | +$14.16 | +$8.74 |
| **November 1–26 primary, one-minute delay** | **365** | **+$0.85** | **−$2.80** |
| Same decisions, two-minute delay | 365 | +$1.99 | −$1.66 |
| Same decisions, actual same-side exchange prints within two seconds | 223 | +$1.71 | −$0.52 |
| Other November assets, one-minute delay | 1,244 | −$17.05 | −$29.49 |

Amounts use one contract per accepted entry. The primary test made $2.825 before $1.975 in fees, had 14 profitable days out of 26 and a $5.50 peak-to-trough drawdown. Its 95% interval for mean daily stressed P&L was −$0.483 to +$0.175, resampling consecutive three-day blocks across all assets together. Across 11,546 eligible decisions the calibrated forecast had a Brier score of 0.18977 versus 0.18969 for the unadjusted market midpoint. Lower is better.

![Cumulative P&L before fees, after fees and with additional execution costs](panel_holdout.png)

| Asset | Entries | After fees | With 1¢ extra |
| --- | ---: | ---: | ---: |
| Copper | 51 | −$1.15 | −$1.66 |
| DOGE | 68 | +$0.16 | −$0.52 |
| HYPE | 81 | +$0.70 | −$0.11 |
| NEAR | 86 | +$0.62 | −$0.24 |
| ZEC | 79 | +$0.52 | −$0.27 |

## What the models learned

The winner makes a small historical correction to the exchange midpoint. It pools contracts by remaining time, commodity versus crypto, and five-percentage-point probability band. The correction shrinks toward zero with 80 prior observations. Ten minutes before expiry it selects the better side if the spread is at most 2¢ and the estimated advantage after entry fees exceeds 1¢. It crosses one minute later and holds to settlement. It bought YES 335 times and NO 30 times in November. The average entry price was 90.73¢, exposing the rule to infrequent, expensive losses. [Selection record](panel_selection.json) · [Fitted corrections](panel_calibration.json)

The 13 model specifications produced 13,104 model-and-trading-rule combinations. Of 7,310 that met the activity threshold, 62 were positive after stress in every validation period. Those trials share observations and trading rules. The best worst-period daily results were +$0.161 for historical calibration, +$0.115 for boosted trees trained on executed P&L, +$0.090 for direct ridge regression and +$0.089 for a shallow tree predicting probability from the full feature set. The comparable quote-only tree lost $0.121 per day in its worst period. October's full depth-four tree modestly improved Brier score over the midpoint, 0.13760 versus 0.13773, while its log loss worsened, 0.42116 versus 0.42019. Only the validation winner was scored on the primary holdout.

The feature panel contains 1,064,583 decision rows across 267,738 contracts and 16 assets. It combines recent changes in quotes and spreads, open interest, signed trades and VWAP, reference returns and volatility, relative price across venues, published funding, settlement-adjusted digital pricing and contemporaneous moves in other assets. The early trade-only period contributes to a separate trade-based model. Price and size at future execution times are excluded from model inputs. The grid covers four decision horizons, crossing versus capped entries, two exit rules, cost thresholds, volume and spread filters, and side selection. [Feature builder](../../panel_features.py) · [Model and execution search](../../panel_search.py)

## Execution evidence

The public exchange feed showed a same-side aggressive transaction of at least one contract within two seconds of arrival for 223 of the 365 signals. The other 142 had no qualifying print. The full-period stressed mean daily interval on that replay was −$0.298 to +$0.180. The independent pinned archive covers November 1–24. Its price or absence agreed with Kalshi on **all 340 overlapping signals**. A print establishes that another participant traded there. Available size depends on the book at the moment of arrival. [Transaction replay](panel_prints.py)

At 10:35 p.m. ET on November 26 the frozen rule evaluated all five primary markets in real time. Only copper qualified. Its indicated NO ask was 64¢ and its estimated advantage after fees was 1.77¢. At the scheduled one-minute arrival, both a REST depth snapshot and the independently recorded WebSocket book priced a one-contract purchase at 72¢. Copper settled NO. The paper trade earned $0.2658 after fees. The Git receipts preserve both the signal and the paper entry before settlement. The 8¢ move between decision and entry exceeded the model’s initial advantage. [Timestamped receipt](panel_forward_receipt.jsonl)

The fresh captures provided 70 paired side-and-horizon observations across ten contracts. All 70 arrival books had an update within one second. The mean absolute difference between the same-minute candle and the one-contract book price was 0.14¢, the largest was 2¢, and all 70 agreed on whether the original limit was marketable. These observations cover roughly 23 minutes on one evening. A single winning forward trade carries little weight against the 26-day holdout. [Depth replay](panel_depth.py)

## Separate hypotheses

The structural test bought YES on a lower strike and NO on a higher strike from the same hourly event. Together those legs pay at least $1 at settlement. We scanned every ordered pair for BTC, ETH, SOL and XRP at each comparable minute from 20 to five minutes before close. The first week, October 26–November 1, had 657 events and 10,489 comparable event-minutes. The November 16–22 confirmation had 656 events and 10,494 comparable event-minutes. **Zero** offered a combined minimum payout margin of at least 1¢ after both fees. No legs were submitted, even in simulation. Sub-minute dislocations remain outside this test’s resolution. [Spread replay](vertical_spreads.py)

Across 11 Kalshi crypto Perps, a separate rule looked for one expensive and one cheap contract relative to each asset’s own trailing two-hour basis against Binance. It reserved room for crossing the Kalshi spread on both legs and required 30 basis points to cover fees and execution risk. The widest gap was 22.58 bp in 1,428 eligible September–October hours and 8.03 bp in 589 November hours. Neither period generated a trade. The external reference archive ended at November 26 00:00 UTC, so November 26 itself lacked that reference. The 5 bp per-fill fee in this screen is an assumption. [Perps study](perps_relative.py) · [Kalshi Perps fees](https://help.kalshi.com/en/articles/16071417-perps-fees-explained)

## Historical coverage and replication

- **Public transactions.** 350 daily files from December 10, 2025 through November 24, 2026 contained 835,421,837 qualifying trade records from 265,024 contracts. The local archive retains 3,841,797 active market-minutes with count, size, taker side and prices. Across 16 sampled minutes, all 738 exchange transactions reconciled in aggregate count, size, YES-taker size and VWAP. [Pinned trade release](https://huggingface.co/datasets/TimeSeventeen/Kalshi/tree/a8660e12c44feb2e9542e40d7e741b72d90d96c4)
- **Tradable quotes.** 2,109,497 distinct quoted market-minutes from 140,706 contracts span July 23 through November 26. The pinned 81-day mirror was joined to 61 official exchange days. All 243,379 overlapping bars agreed on bid, ask, volume and settlement. An additional 660 bars sampled across four dates matched exchange bid/ask closes. Some markets have missing, one-sided or stale observations. [Pinned quote release](https://huggingface.co/datasets/papylove/kalshi-15m-data/tree/7b6e986c29a342e975b24c84965a325955ec21ab) · [Kalshi archive](https://docs.kalshi.com/getting_started/historical_data)
- **References and depth.** Local data include 7,274,880 Binance USD-M minute bars, 2,806,249 Kalshi Perps minute bars, 4,607,079 BTC binary tick records, 5,118,715 BRTI records and 44,743,044 spot observations from the BTC recorder. Binance futures are a reference-price proxy. Coverage differs by venue and instrument. The book captures cover a short prospective window. [Binance public data](https://github.com/binance/binance-public-data) · [Pinned BTC recorder release](https://huggingface.co/datasets/narutowindy/kalshiBTC15min/tree/6c729b59f42e002fc8fe9dce2fe5abbda86a1d11)
- **Fees.** The binary and ladder series used the standard quadratic taker schedule. Each immediately matched entry or exit pays the scheduled fee, and settlement pays the contract outcome. The extra 1¢ per leg is a separate sensitivity. [Kalshi trading fee schedule](https://kalshi.com/docs/kalshi-fee-schedule.pdf)

From the repository root, the following commands rebuild the historical study. Data and detailed ledgers stay in the Git-ignored output directory. The optional research dependencies are isolated from the live tools.

```bash
export PYTHONPATH=src:research KALSHI_ENV=prod
panel() { uv run --with-requirements research/panel-requirements.txt "$@"; }
root=output/panel
for source in mirror ticks official underlying flow perps; do
  panel research/panel_data.py "$source" "$root"
done
panel research/archive/2026-11/panel_audit.py "$root"
panel research/panel_features.py "$root"
panel research/panel_search.py select "$root"
panel research/panel_search.py score "$root"
panel research/archive/2026-11/panel_prints.py fetch "$root"
panel research/archive/2026-11/panel_prints.py score "$root"
panel research/archive/2026-11/panel_prints.py exchange "$root"
panel research/archive/2026-11/vertical_spreads.py fetch "$root/verticals"
panel research/archive/2026-11/vertical_spreads.py score "$root/verticals" > "$root/verticals/summary.json"
panel research/archive/2026-11/perps_relative.py "$root"
```

To paper-score the next eligible decision, use `panel research/archive/2026-11/panel_forward.py "$root/new-forward.jsonl"` with a new filename. To replay the five preserved depth files, use `panel research/archive/2026-11/panel_depth.py "$root"`. The recorder's original depth files are local and the observed forward decision has a committed receipt. [Forward record](panel_forward_receipt.jsonl)
