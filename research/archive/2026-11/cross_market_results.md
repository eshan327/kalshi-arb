# Kalshi strategy confirmation and paper books

November 27, 2026. No strategy passed the project's execution, cost and out-of-sample criteria. The weekly Kalshi momentum–funding blend earned money on both entry days, but its uncertainty, concentration and independent transfer all prevent a deployment case. Four-anchor gold's recent gain reversed in the reserved earlier period. The forecast-free basket test found occasional price discrepancies and zero supported executions. All figures below are simulated. [Frozen specifications](cross_market_protocol.md) · [Full scores](cross_market_metrics.json) · [Per-order ledgers and source checksums](cross_market_ledgers.zip)

## 15-minute gold and silver

Five minutes before expiry, convert the Kalshi metal Perps midpoint to dollars per ounce. Estimate its difference from the Pyth settlement reference using the median of the four most recently **published** settlement observations within 90 minutes. Combine the dispersion of those differences with a 60-minute exponentially weighted volatility estimate. Buy one YES or NO only when the estimated payout exceeds the quoted price, conservative fee reserve and 2¢ hurdle. Hold through official settlement. The execution comparison below requires both the offer one minute later and a whole-contract, same-direction transaction within the next two seconds. Charge the worse of the two prices within the original limit, the scheduled fee and 1¢ per filled contract. An external print indicates a feasible price and quantity for someone. Our place in the queue is unknown.

| Expiry dates, UTC | Gold fills | Gold after fees | Gold with 1¢ stress | Silver fills | Silver with 1¢ stress |
| --- | ---: | ---: | ---: | ---: | ---: |
| Sep 11–30 | 306 | −$4.54 | −$7.60 | 115 | −$2.82 |
| Oct 1–11 | 128 | −$11.75 | −$13.03 | 71 | +$5.16 |
| Oct 26–Nov 10 | 179 | +$3.97 | +$2.18 | 104 | −$3.34 |
| Nov 11–26 | 171 | +$2.47 | +$0.76 | 116 | −$7.87 |
| **63 evaluated calendar days** | **784** | **−$9.85** | **−$17.69** | **406** | **−$8.88** |

![Cumulative gold and silver stressed returns, starting flat in each study window](cross_market_metals.png)

Gold lost $2.56 on its fills before any fees. Scheduled fees cost $7.29 and the 1¢ stress cost another $7.84. There was also a large difference between filled and missed signals. Valuing every order at its original decision limit, including costs, the 718 missed orders averaged +5.50¢ at settlement and the 784 filled orders averaged −11.49¢. The groups had different initial prices. This diagnostic shows why crediting every signal at the decision price misstates what the rule could earn.

Gold produced 1,502 signals and 21 profitable calendar days. Its biggest profitable day earned $3.47 and its worst lost $5.80. Peak-to-trough drawdown using daily closes was $21.76. Its 95% interval for mean stressed daily P&L was −$0.66 to −$0.08. The bootstrap resampled consecutive three-day blocks separately within each study window. The single-anchor variant lost in three of the four gold subperiods. On silver it gained in both earlier subperiods and lost in both later ones. The four-anchor gold forecast also scored worse than the matched decision midpoint on Brier score in all four splits. October 12–25 was used in earlier model research and is excluded from these totals. [Earlier metals study](holdout_results.md)

## Weekly momentum and funding on perpetual futures

Rank eligible crypto assets by prior 28-day spot momentum, trailing seven-day funding carry, or an equal-weight average of their two percentile ranks. The blended rule buys the two strongest rankings and shorts the two weakest. Each flat-start seven-day cohort targets $100 per leg, capped at $400 gross at execution. Actual same-direction volume known before submission caps each order. The strict Kalshi replay caps it again to new directional trades in the arrival minute, uses the worse supported price, and liquidates against subsequent adverse quotes and trades. Costs include signed funding and 12 bp plus 5 bp per venue fill. All filled positions closed and the audit found zero flagged funding gaps. These are totals from repeated capital allocations at fixed size. Monday and Wednesday cohorts overlap.

| Strict after-cost P&L | Kalshi Monday, 25 weeks | Kalshi Wednesday, 25 weeks | Binance Monday, 156 weeks | Binance Wednesday, 156 weeks |
| --- | ---: | ---: | ---: | ---: |
| 28-day momentum | +$61.84 | −$4.65 | −564.94 USDT | −619.62 USDT |
| Seven-day funding carry | −$53.19 | −$27.20 | −336.61 USDT | −117.13 USDT |
| Equal-rank blend | +$52.15 | +$9.75 | −547.78 USDT | −431.23 USDT |
| Inverse momentum | −$15.56 | +$17.42 | −60.26 USDT | −30.77 USDT |

Removing the single best contributing Kalshi asset leaves +$21.70 Monday and −$23.25 Wednesday for the blend. Three-week block intervals for mean dollars per week were [−1.15, +5.83] and [−3.17, +5.10]. The independent transfer used twelve named assets outside the Kalshi research basket and the 2023–25 Binance USDT perpetual and spot records. Its corresponding intervals were [−5.33, −1.87] and [−4.67, −0.85] USDT. The transfer used the adverse one-minute trade extreme and directional volume, including the final traded minute before EOS mandatory settlement. The universe was chosen retrospectively. The monthly manifest contains 1,762 checksum-verified files and 14 unavailable files, with supplemental daily archives for missing hourly funding marks and the EOS exit. [Binance archive specification](https://github.com/binance/binance-public-data) · [EOS settlement notice](https://www.binance.com/en/support/announcement/detail/1e89a9ca957c4b0ca7502e60b993e201) · [Kalshi fees](https://kalshi.com/docs/kalshi-fee-schedule.pdf)

## Quarterly cash-and-carry

A separate strategy buys up to $1,000 of each of BTC and ETH spot and shorts matching Perps units. It holds for a calendar quarter and reserves another 50% of spot notional as short collateral. The conditional variant enters only when realized, previously published 28-day funding projects enough income to clear both legs' costs and capital. Quantities use a conservative 0.001 BTC or ETH research increment on Binance and whole contracts on Kalshi. Spot and Perps use adverse execution-minute prices. Binance checks both legs' directional volume. Kalshi uses the actual Perps tape and total Coinbase spot volume. All unconditional target legs met modeled entry and exit capacity. These simulations assume available account access and omit exchange liquidation execution.

| Unconditional entry | Asset-quarters | After transaction fees | With 5 bp per fill and 4% annual capital hurdle | Profitable quarters under stress |
| --- | ---: | ---: | ---: | ---: |
| Binance 2023–25 | 24 | +461.98 USDT | +56.18 USDT | 5 / 12 |
| Binance Jan–Sep 2026, reserved transfer | 6 | +11.32 USDT | −89.20 USDT | 0 / 3 |
| Kalshi Perps + Coinbase, Q3 2026 | 2 | −$14.59 | −$49.88 | 0 / 1 |

The conditional rule earned 60.97 USDT stressed over four active historical quarters. It took zero positions in the three reserved 2026 Binance quarters. Kalshi's Q3 decision lacked the required 28-day lookback coverage under the frozen gate. The cash hurdle assumes 4% on 150% of entry spot notional and is a research assumption. Even before that capital charge, the stressed unconditional 2026 Binance result was approximately −0.74 USDT. Nine of 24 historical Binance short legs and two of six in 2026 fell below 5% estimated collateral-to-short-notional at an hourly mark high. The mark check omits intrahour liquidation and collateral mechanics. Historical profits therefore also depend on an optimistic ability to hold through adverse moves.

## Hourly relative pricing and complete race baskets

| Rule | Confirmation coverage | After fees and 1¢ per acquired contract |
| --- | --- | ---: |
| Price the 15-minute BTC/ETH binary from adjacent hourly thresholds | Oct 26–Nov 1 and Nov 16–22, seven joint fills | +$1.73 |
| Same rule, Sep 1–30 at six expiries per day | 350 priced brackets, 17 orders, six joint fills | −$1.98 |
| Same rule, Oct 1–25 at all hourly expiries | 1,157 priced brackets, 94 orders, 40 joint fills | −$5.11 |
| Same two-week rule on SOL and XRP | Two joint fills | −$0.38 |
| Reverse the comparison and price BTC/ETH hourly contracts from the 15-minute quote and Perps volatility | Nov 9–26, 834 comparable markets, nine signals, two joint fills | −$0.39 |
| Buy a payout-bounded Coin Race basket | Nov 9–26, 1,704 races, 16,296 synchronized decision books, two signaled baskets | $0.00 on zero of eight legs filled |

BTC and ETH each lost in both extended months. In the reverse test, forecasts on selected orders scored 0.2068 against a 0.1882 midpoint Brier score. The basket test bought all five YES contracts or a subset of NO contracts when conservative payout bounds, including fractional ties, covered the cost of every leg. Including the Oct 1–Nov 8 diagnostic brings the total to 5,400 races, 55,909 five-runner books and four signaled baskets. None of the 18 indicated legs had both an arriving offer and a qualifying same-direction trade inside its cap. Minute closes do not establish atomic five-leg execution.

## Corrections and prospective observations

The Kalshi archive supplies some dollar quotes in a field named `close` and newer responses in `close_dollars`. Earlier readers skipped the first representation. After correcting this, 117 closing-fix confirmation races yielded thirteen indicated opportunities worth $0.60 stressed at earlier quotes. Neither five-second transaction test filled a single contract. All 186 January passive BTC decision books were recovered. The original midpoint rule posted 92 quote pairs, filled 83 legs and lost $0.61 under stress. The independently frozen transaction-reference variant lost $5.00. [Corrected execution study and ledgers](followup_results.md)

The November 27 05:30 UTC off-schedule race observation abstained and correctly recorded all five payouts. At 05:40 UTC the registered gold book valued YES at 30.66¢ against a 24¢ offer. Its 24¢ limit found insufficient displayed quantity a minute later. It recorded a miss and zero P&L. At 05:50 UTC both BTC and ETH had a digital book and two valid hourly brackets. Both rules abstained. The first scheduled five-runner closing-race decision also abstained.

The prospective book covers 28 days from November 27 05:30 UTC, with 2,688 scheduled gold decisions and 672 BTC and 672 ETH hourly decisions. The separate Coin Race fixing campaign covers 672 quarter-hour expiries beginning November 27 05:45 UTC. The earlier weekly momentum paper cycle is scheduled for November 30 and December 7. These are local, read-only processes and require the Mac session and connectivity. Missing observations remain visible in the status command. Evaluate the original rules at the end of their registered windows, including costs, missed orders, concentration and calendar-block uncertainty. A prospective paper fill establishes available displayed size for a small simulated order. [Frozen paper protocol](cross_market_protocol.md)

## Reproduce the research

From the repository root, use the existing panel and public data caches described in the earlier execution study. Production market reads use the project's existing local credentials. The public Binance downloader verifies the publisher's checksums. The current portfolio studies have separate ledgers and units. Adding their P&L would mix overlapping trades, venue currencies and capital budgets. [Prior data preparation](followup_results.md)

```sh
panel() {
  PYTHONPATH=src:research KALSHI_ENV=prod KALSHI_SIGN_PUBLIC_READS=1 \
    uv run --with matplotlib --with-requirements research/panel-requirements.txt --env-file .env python "$@"
}
panel research/weekly_cohorts.py
panel research/perps_portability.py fetch
panel research/perps_portability.py score
panel research/quarterly_carry.py
panel research/cross_market_binary.py hourly
panel research/cross_market_binary.py metals
panel research/cross_market_binary.py earlier-metals
panel research/hourly_archive.py
panel research/archive/2026-11/reverse_hourly.py
panel research/archive/2026-11/race_baskets.py
panel research/archive/2026-11/cross_market_results.py publish
panel research/archive/2026-11/cross_market_results.py paper
```
