# Kalshi 15-minute and Perps strategy tests

November 26–27, 2026 · US Eastern project session · All P&L is simulated US dollars.

**Weekly crypto momentum produced the largest gain and the clearest execution problem.** The frozen signal earned $97.07 after fees, funding, extra slippage and closing the last position when public trade volume limited each fill. Filling the intended positions at the displayed side of the market lost $51.56. One coin contributed $112.21 to the profitable version. A rule that waits to observe volume and then requires fresh transaction evidence earned $1.95 over the same period, with a three-day block interval spanning losses. The original 15-minute calibration remains a paper benchmark. [Frozen protocols](replication_protocol.md) · [Machine-readable results](followup_metrics.json) · [Order, fill and equity ledgers](followup_ledgers.zip)

## Weekly Perps momentum

The six-model search used Coinbase USD price histories for the 18 direct-USD assets in the universe, starting in October 2019 or at the first available quote. The winner ranks eligible assets every Monday on the previous 28-day spot return. It buys the two leaders and shorts the two laggards with a $100 target per leg. Decisions require a current Kalshi quote within a 1% spread. The simulated rebalance arrives one hour later, uses whole contracts, crosses the spread, charges actual funding and carries any missed exits. The $400 target describes gross exposure at rebalance. Partial fills and subsequent price moves can take exposure above that target. The study does not simulate account margin calls, collateral interest or liquidation by the exchange.

The spot proxy earned $364.95 in 2020–21, $177.41 in 2022–23 and $229.96 in 2024–25 after a 17 bp cost per change in notional. The fixed rule earned another $129.72 in January–July 6, 2026 on spot proxies. This history uses today's available product universe, has simulated short exposure and contains no historical Kalshi fills. The winning rule was committed in `e7f3b00` before the main venue replay. [Frozen selection](momentum_selection.json)

| Kalshi execution or control | June 1–July 6 | July 7–November 26 |
| --- | ---: | ---: |
| Weekly momentum, full size at quote | −$11.02 | −$51.56 |
| Weekly momentum, limited to same-side trades for 60 seconds | +$20.74 | +$97.07 |
| Equal-weight long-only, same volume constraint | +$13.50 | +$74.14 |
| Reverse momentum, same volume constraint | −$4.99 | −$64.20 |

Both periods start flat and include an exit audit for remaining lots. For the main portfolio, 2,253 of 9,342 requested lots were available under the 60-second trade-volume rule. The three remaining shorts closed within 24 minutes of the liquidation decision. Closing prices used the worse of each trade and that minute's adverse quote extreme. At the main test's end the fee-only P&L was $99.05. The stressed daily mean had a 95% block interval of −$0.78 to +$2.22 with three-day blocks and −$0.96 to +$2.37 with 28-day blocks. June's three-day interval was −$0.36 to +$1.52. The June replay applies the same cost hurdle for comparability. The cited 12 bp fee schedule took effect July 7. [Kalshi Perps fee schedule](https://kalshi.com/docs/kalshi-fee-schedule.pdf) · [Trade fields](https://docs.kalshi.com/margin-rest/market/get-trades)

ZEC contributed $112.21 and the other positions together lost $15.13 under the main volume constraint. Gross exposure reached $874.44. Net exposure at daily marks ranged from −$231.93 to +$239.57. Reducing the fill window to 15 seconds raised stressed P&L to $208.05, raised peak gross exposure to $1,271.85, and left positions that needed up to 89 minutes to close. This was a sensitivity check after the primary test. It illustrates how missing orders alter the portfolio. A 5 bp increase in execution costs cannot reproduce that effect.

![Cumulative stressed equity for the selected rule and long-only benchmark](momentum_transfer.png)

**Prospective size check.** The four indicated legs in an off-schedule public-book observation required 476 lots. Displayed depth covered all 476. Only 18 lots appeared in the same direction on the following minute's public tape. WLD alone displayed 1,098 lots at the best bid for a 414-lot sale and had zero qualifying sale prints. These were timestamped quotes and trades. No orders were submitted. A second read-only observation is registered at the actual Monday decision on November 30, 00:00 UTC, with execution sampling at 01:00 UTC. That observation is still pending. [Receipts and order ledgers](followup_ledgers.zip)

## An order size knowable before entry

The partial-fill result suggested a tradable variation. Observe the first minute of same-side public volume, cap the order quantity to that volume, and execute two minutes after the scheduled rebalance. A later trade cannot influence the order size. The primary portfolios had already been examined when this variation was frozen in `1c6ad45`. Its P&L is exploratory and shares the same return history.

| Delayed execution of the capped order | June 1–July 6 stressed | July 7–November 26 stressed |
| --- | ---: | ---: |
| Full capped order at the later bid or ask | +$20.53 | +$96.21 |
| Volume restricted again by independent trades in the later minute | +$16.39 | +$1.95 |

All residual positions in these replays were closed against subsequent transaction evidence. The stricter main replay earned $3.35 after regular fees and funding, reached $971.80 gross and received evidence for 725 lots across its original trading and terminal-exit windows. ZEC contributed $158.10. The other coins together lost $156.15. The 95% interval for daily stressed P&L was −$1.51 to +$1.34 with three-day blocks. June's corresponding interval was −$0.71 to +$1.70. Neither interval clears the research threshold.

A second off-schedule prospective observation exercised the causal rule. VVV alone produced a nonzero size of eight lots. Two minutes after the original book observations, the live ask ladder displayed all eight at a $2.69335 volume-weighted price per lot. This checks order sizing and depth once. Its entry alone supplies no return observation.

The November 30 registered paper cycle samples the actual Monday clock, records the original and volume-capped depth, then holds any capped paper entries for one week. The exit observation is registered for December 7 at 01:02 UTC. It charges both sides and posted funding, retries missing displayed size, and reports remaining inventory separately. This flat-to-flat cycle adds a terminal close even if the next weekly ranking would retain a coin. Both future outcomes depend on the local Mac login staying active. [Execution and exit ledgers](followup_ledgers.zip)

## Fifteen-minute pricing and replication

| Rule and confirmation period | After scheduled fees | Stress and execution evidence |
| --- | ---: | --- |
| Five-coin race, Nov 9–26 | −$1.96 on 88 one-minute quote fills | −$2.84 with 1¢ per fill. Zero of 132 signals had a qualifying same-side print within two seconds. |
| Race closing index average, Sep 11–30 | $0.00 on transaction replay | 117 scored races. Thirteen indicated opportunities, zero fills under either same-side transaction or opposite-side trade-through. |
| Fifteen-minute price from neighboring hourly strikes, Nov 9–15 and 23–26 | +$0.32 on five print-supported fills | +$0.27 with 1¢ per fill, concentrated on two profitable days. Development lost $0.75 on eleven stressed fills. |
| Three-leg range replication, same November dates | +$0.13 across 23 print-supported legs | −$0.10 stressed. Only two fully hedged baskets and eleven partial baskets. |
| Spot-hedged Perps funding, Oct 1–Nov 26 | −$0.30 on ten completed positions | −$0.47 stressed. One additional XRP spot lot could not meet the venue's $1 minimum on exit. |

The race search compared 108 combinations of correlated-price forecasts, native midpoint blending and trading rules. Forty-three satisfied the activity threshold. The winner still lost money in one development fold. The main sample contained 1,704 races and 1,088 eligible decisions. The selected forecast's Brier score per race was 0.67566 against 0.67069 for normalized market midpoints. A two-minute delay yielded +$0.41 before additional stress and −$0.38 after it. In the prospective November 26 23:30 ET race, the ten-minute rule abstained because XRP lacked a two-sided decision book. [Selection](race_selection.json) · [Prospective receipt](race_forward_receipt.jsonl)

The second race rule modeled the partial sixty-second CF Benchmarks closing average, using the exact opening fix, only fixes available by a two-second embargo, trailing five-minute covariance and doubled remaining volatility. All 60 diagnostic and 117 confirmation races with complete records reproduced official cash settlement, including the tie rules. After decoding both archived quote formats, the thirteen indicated holdout trades earned 59.89¢ stressed at earlier asks. Neither transaction check filled any of the thirteen. In a separate live observation the model put all 1,024 simulation draws on SOL 30 seconds before expiry. SOL won. The displayed prices offered no qualifying entry. [Decision, depth and settlement receipt](fixing_forward_receipt.jsonl)

The hourly tests covered 512 confirmation expiry–asset pairs across BTC and ETH. Crossing all legs generated zero qualifying guaranteed baskets. The directional interpolation rule's stressed three-day interval was −$0.071 to +$0.156 per day. November binary outcomes also appeared in previous project studies. These tests introduced new hourly instruments, order timing and execution evidence. A separate depth observation found a one-lot price on each leg of six sampled baskets. It did not establish simultaneous fills.

Spot-hedged funding collected $0.96 in funding on $88.57 of combined completed entry spot notional, lost $0.05 on basis, and paid $1.21 in fees. The study assumed 60 bp per Coinbase Exchange fill, 12 bp per Kalshi fill and 5 bp extra per venue fill for stress. Including the unresolved XRP spot as a total loss gives −$1.42 stressed. Its unexecutable mark implied a much smaller $0.015 net loss on that lot alone. Eleven of eighteen USD spot–Perps pairs met both books' displayed size and spot minimums in a fresh one-lot check. [Coinbase Exchange fees](https://help.coinbase.com/en/exchange/trading-and-funding/exchange-fees)

## Passive BTC spread capture

BTC's observed ten-minute decision spread stayed below the prespecified 2¢ minimum across all 2,368 November books in the two study periods. All 186 January observations had two-sided quotes after correcting the archive decoder. The frozen midpoint rule posted 92 quote pairs, received 83 strict fills, and earned $0.22 after fees. An extra cent per fill turned that into a $0.61 loss. A separately frozen rule used the previous thirty seconds' transaction VWAP and quoted five cents to either side, provided that a whole-lot trade occurred within the last five seconds. The sample used the same six UTC expiry hours per day across January and November. November also required nonmarketable order prices against the current quote. The separately frozen January VWAP experiment retained its original transaction-only marketability assumptions. Each side could fill independently during the minute after submission. All filled contracts settled, including adverse one-sided positions.

| Period | Events quoted on both sides | Strict fills | Both sides filled, stressed | Only one side filled, stressed | Total stressed |
| --- | ---: | ---: | ---: | ---: | ---: |
| Nov 2–8 diagnostic | 30 | 29 | +$0.33 | +$0.16 | +$0.49 |
| Nov 9–26 confirmation | 55 | 67 | +$0.99 | −$4.69 | −$3.70 |
| January transaction transfer | 113 | 107 | +$0.82 | −$5.82 | −$5.00 |

The strict simulation required an opposing aggressor to trade through the resting limit. Even allowing a fill at the limit lost $1.39 stressed in November and $4.33 in January. Rounding the fee on each strictly filled contract up to a whole cent made the corresponding stressed losses $4.11 and $5.66. The adverse selection on unpaired positions outweighed earned spread.

## Verification and operation

The selection files, protocols and prospective receipts are tracked in Git. The local `output/` directory contains the full exchange and spot caches. The compact ledger archive includes every reported forward decision for the two race models, the holdings and exit trades used to reconcile weekly P&L, the passive BTC orders, and the range and funding replays. Earlier project coverage, including the completed BTC forward check, is documented separately. [Earlier BTC, crypto and metals tests](holdout_results.md) · [Previous paper benchmark](panel_results.md)

At verification, the first four completed calibration cycles had zero entries and the next cycle was registered. The full research-enabled suite passed 107 tests.

The prior calibration process records an append-only JSONL file per quarter-hour in `output/panel/paper/`. Its macOS login service is `com.apex.kalshi-calibration-paper`. The separate one-time Monday capacity check is `com.apex.kalshi-momentum-depth`, with its receipt in `output/perps-momentum/monday-2026-11-30-gated.jsonl`. The one-week paper settlement service is `com.apex.kalshi-momentum-paper-exit`. All three require the current Mac login and an awake, connected computer. Use `launchctl list` followed by the service name to inspect it, and `launchctl remove` followed by that name to stop it. A paper receipt records an abstention or missing arrival when the required evidence is unavailable.

From the repository root, use the existing panel archive described in the previous study. CF data require authorized feed access. The following commands read market data and write local results. The funding and Perps fee assumptions appear above. Decision logs preserve the observed timestamps.

```bash
export PYTHONPATH=src:research KALSHI_ENV=prod
panel() { uv run --with-requirements research/panel-requirements.txt --env-file .env python "$@"; }
panel research/range_replication.py fetch output/replication
panel research/range_replication.py score output/replication
panel research/hourly_implied.py output/replication
panel research/hedged_funding.py output/hedged-funding
panel research/archive/2026-11/paired_depth.py output/replication/fresh-books.json
for step in fetch select test; do panel research/archive/2026-11/coin_race.py "$step" output/coin-race; done
for step in fixings bars score; do panel research/archive/2026-11/fixing_race.py "$step" output/fixing-race; done
for step in spot select exchange test sensitivity launch gated; do
  panel research/perps_momentum.py "$step" output/perps-momentum
done
panel research/archive/2026-11/momentum_exit.py output/perps-momentum
panel research/archive/2026-11/momentum_exit.py output/perps-momentum --launch
panel research/archive/2026-11/passive_binary.py output/passive-btc
panel research/archive/2026-11/passive_binary.py output/passive-btc --trade-reference
panel research/momentum_depth.py output/perps-momentum/new-depth-observation.jsonl
# For a new scheduled cycle, use fresh receipt paths, one process for each command.
# panel research/momentum_depth.py ENTRY.jsonl --next-monday
# panel research/momentum_paper_exit.py ENTRY.jsonl EXIT.jsonl
uv run --with matplotlib --with-requirements research/panel-requirements.txt research/archive/2026-11/followup_results.py
uv run --group dev --with-requirements research/panel-requirements.txt pytest -q
```
