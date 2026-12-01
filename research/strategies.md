# Kalshi trading strategies

The BTC skew rule earned $233.58 on a $1,000 account in a 153-day Kalshi replay from July through November 2026. Most of the gain came in November, when the rule was short BTC. On the 15-minute binaries, several pricing models found apparent bargains. Requiring the offer to hold until the order arrived often erased the gain.

The paper test tracks BTC skew, the trend and volatility portfolio, and a BTC 15-minute pricing rule with and without Polymarket quotes. The four-model portfolio publishes daily targets. Unless otherwise specified, the perpetuals replays start with $1,000 and binary orders are for one contract. Binance comparison results are in USDT. [Results and execution assumptions](semester_results.md)

## BTC skew breadth

Each day, the rule takes 28 daily log returns from Binance perpetual closes for BTC, ETH, SOL, XRP, ADA, BCH, LTC and LINK. Each coin listed on Kalshi that day votes long if its returns have positive sample skewness and short if the skewness is negative. Six positive and two negative votes give a 50% long BTC target. Two positive and six negative votes give a 50% short target. Position size is capped at the lesser of account equity and $1,000 before applying that percentage. An even split calls for cash. A Wednesday order uses prices through Monday’s UTC close and rounds down to whole lots in either direction.

From July 1 through November 30, BTC-only skew earned $170.10. Buying BTC at the breadth rule’s target size regardless of direction lost $166.51. The breadth account’s largest peak-to-trough loss was $99.38 after fees, funding and simulated execution costs. A separate account that traded only July and August lost $40.52. Lookbacks of 14, 21, 28, 35 and 42 days all made money from September through November. A 56-day lookback lost money. The rule was chosen using these dates. Its seven-day block bootstrap gave a 95% P&L interval of roughly −$62 to +$562. The forward test tracks the original breadth rule, BTC-only skew, size-matched long BTC and cash. [Daily lots, fills and controls](validation/skew_extension.zip) · [Lookback checks and registration](validation/skew.zip)

![BTC skew equity and daily position](validation/skew.png)

## Price trend and implied volatility

**Price trend** buys each of the eight Kalshi crypto perpetuals whose price rose over the preceding 56 days and shorts each one that fell. It uses the same two-day data lag as BTC skew. Each coin gets equal weight, so a broad rally can leave the whole basket long. The benchmark holds BTC with the same target net dollar exposure.

The original Binance test compared 1, 3, 7, 14, 28 and 56 days. Only 56 made money after stressed execution costs in both 2024 and 2025. Its 2025 gain was 5.98 USDT. The Kalshi test covered 149 daily decisions. Consecutive 56-day signals shared 55 days of returns. At 00:01 UTC, lookbacks of 49, 56 and 63 days earned $163.61, $235.16 and −$28.48. Of nine lookbacks tested on Kalshi, only 56 beat its BTC benchmark at that time. Moving the same orders to 12:01 UTC gave $145.63 against $210.82 for BTC. [Lookbacks](validation/parameters.zip) · [Both trading clocks](validation/clock.zip)

![Eight-asset trend and benchmark excess across nine lookbacks](validation/trend.png)

**Implied volatility** buys the basket when Deribit’s BTC implied volatility index has risen over three days and shorts it when the index has fallen. **Trend plus volatility** combines this position with each coin’s trend position. Each component’s weight is inversely proportional to the volatility of its portfolio returns over the preceding 60 days. Opposing orders offset before execution.

Starting flat on November 1 and closing November 26, volatility alone earned $47.08 and trend alone earned $160.59. The combination earned $77.68 against $79.50 for matched BTC. From July through November the combination lost $3.39 and its benchmark lost $58.58. An earlier search tested 367 portfolios built from seven signals, including funding carry, trade flow, price–flow divergence, reversal and learned returns. It also tested equal weights and a two-thirds agreement rule. Five portfolios passed the period checks. All five held similar trend and volatility positions, and none had a positive lower confidence bound after accounting for the number tested. [Combined rules and five finalists](archive/2026-11/signal_universe_results.md) · [November ledger](semester_perps_results.json)

![Trend plus implied volatility against matched BTC in November](semester_perps_equity.png)

## Learned returns and relative strength

The **four-model portfolio** forecasts the direction of each coin’s next-day return after funding. Its inputs include price trends and pullbacks, volatility, downside moves, volume, aggressive buying, intraday returns and performance relative to BTC and peers. Ridge regression, Huber regression and boosted trees estimate volatility-scaled returns. Logistic regression estimates the probability of a gain. Each model casts one vote on direction. The portfolio smooths the average vote with a seven-day half-life, then goes long coins with positive scores and short coins with negative scores.

Training used 2022–23 observations whose returns were known before 2024. Two funding inputs were often unavailable at order time, so the daily model omits them. At 00:01 UTC it earned $301.15 against $318.20 for matched BTC. At 12:01 it earned $337.37 against $289.60. Training on 2022 alone cut the 00:01 result to $99.54. Using 2023 alone raised it to $527.24. A seven-day ridge forecast using only price earned $284.92 at 00:01, though researchers identified it after seeing the Kalshi results. The search covered 324 rules, including single factors, signal combinations, alternative horizons and ranked portfolios. Of those, 100 made money. After adjusting for the number tested, none had a positive lower confidence bound for its gain over BTC. [Model data, fits and parameter checks](validation/models.zip)

**Relative strength and reversal** trade differences between coins. One daily rule shorts coins that outperformed BTC over 28 days and buys underperformers. It gained 571.08 USDT on eight other Binance assets and lost $161.47 on Kalshi in November. A weekly rule first subtracts the return implied by each coin’s sensitivity to BTC. It ranks 28 days of those residual returns. Continuation buys the top two and shorts the bottom two. Reversal takes the opposite positions. Both hedge their estimated BTC sensitivity. Over 149 Kalshi days, continuation lost $10.64 and reversal earned $105.73. Their respective BTC controls lost $69.56 and gained $55.99. Hedging the trend and volatility basket’s net dollar exposure with BTC lost $40.05. Partial fills could leave either hedge incomplete. [Relative portfolios](validation/crypto_perps.zip) · [Transfer tests](validation/transfer.zip)

![Model results at two clocks and three BTC-hedged allocations](validation/model_and_relative_strategies.png)

## Weekly momentum and calendar timing

The **weekly rank trade** holds the two strongest and shorts the two weakest coins by 28-day spot return, targeting $100 per leg. Other versions rank by funding carry, average the carry and momentum ranks, or trade the opposite momentum positions. Across 25 seven-day Kalshi cohorts at each start day, Monday momentum entries earned $61.84 and Wednesday entries lost $4.65. The blended ranks earned $52.15 and $9.75 respectively. On separate Binance assets, the Monday blend lost 547.78 USDT and the Wednesday blend lost 431.23 USDT. [Fixed-week cohorts](archive/2026-11/cross_market_results.md)

In a July–November replay, filling the full momentum order at the quote lost $51.56. Sizing fills from trades in the following minute gave a $97.07 gain, including $112.21 from ZEC. Sizing the order from volume known before submission and requiring new trades to fill it left $1.95. A weekly **BTC-or-cash** rule held BTC when its 56-day return was positive on Monday. It lost $23.86 in July–August and $49.23 in September–November. [Weekly positions and depth](archive/2026-11/followup_results.md) · [BTC timing](validation/venue_checks.zip)

![Weekly momentum under three execution assumptions](archive/2026-11/momentum_transfer.png)

## Funding, basis and metal pairs

Funding is paid on open perpetual positions. When the rate is positive, shorts collect. A spot hedge can offset price exposure, but its price can move relative to the perpetual while the trade is open.

| Trade | Position and reason to enter | What happened |
|---|---|---|
| Unhedged funding | Take the receiving side of the last published rate and hold to the next payment. A shorter trade enters just before payment if the prior rate exceeds 34 basis points of round-trip costs. | Price moves dominated the longer holds. Across 7,547 crypto payments, the prior rate triggered the shorter trade once. The next rate was zero, with no volume in either trade window. |
| Spot–perpetual carry | Buy spot and short the same quantity of the perpetual. Compare entries based on a funding forecast with unconditional entries. The quarterly BTC/ETH trade also reserves margin and charges for tied-up capital. | Ten completed short-term trades lost $0.47. Some XRP spot remained open. The unconditional Kalshi/Coinbase quarterly trade lost $49.88 after costs. |
| Cross-venue funding | Hold opposite positions in the same coin on Kalshi and Binance to collect the funding difference. | In October the trade collected $2.94 in funding, paid $2.33 in fees and lost $0.75 on the basis. Execution and capital costs brought the net loss to $2.24. |
| Relative crypto basis | Short the coin trading furthest above its own two-hour Kalshi/Binance basis and buy the cheapest on the same measure. | After allowing for the cost of crossing the spread at exit, the widest gap was 22.58 basis points. The 30-basis-point entry rule placed no orders. |
| Metal basis and pairs | One trade bets on a metal perpetual’s premium to its published Pyth fixing narrowing within five minutes. Another trades a standardized silver/gold or palladium/platinum spread. It sizes the hedge from recent returns and exits on convergence or after five sessions. | Gold and silver fixing trades lost 10.53 and 11.03 basis points per entry. In November, silver/gold lost $8.53. Palladium/platinum earned $33.94, including $22.72 on two trades where only palladium filled. |

Other tests ranked coins by carry, trend, breakouts, realized risk, session and weekday returns, crowding, liquidity, price–flow disagreement and lagged macro data. The portfolios traded signal direction, ranked coins against each other, or balanced long and short dollars after capping each position. With balanced dollars, 14-day carry earned $1.79 on Kalshi. Excluding the most profitable coin turned that into a $141.77 loss. [Funding and metals](validation/venue_checks.zip) · [Spot carry](archive/2026-11/cross_market_results.md) · [Factor and venue comparisons](archive/2026-11/signal_universe_results.md)

![Funding cash flows and metal-pair results](validation/carry_and_spreads.png)

## Fifteen-minute settlement and cross-venue pricing

The **CF Benchmarks pricing model** estimates the probability that the index’s closing average beats the strike. It uses recent volatility to project future fixes and keeps published fixes at their observed values. It buys YES or NO when the estimated payout exceeds the offer plus costs. The XRP model earned $3.76 in October and lost $9.86 on 193 delayed quote matches in November. In one forward paper observation it valued YES at 31.66¢ and set a 26¢ limit. A minute later the offer was 11¢. The simulated order filled, XRP settled NO and the account lost 12¢ including the fee reserve. A fitted adjustment to the midpoint found no XRP trades after fees. Of BTC, gold and silver, only gold had a more accurate November variance forecast when recent returns received more weight. A late-fixing BTC rule found no orders meeting its margin and price limits across 844 contracts. [Pricing model](../src/pricing/asian_pricer.py) · [CF and fixing tests](archive/2026-11/holdout_results.md) · [Volatility forecasts](archive/2026-11/notes.md)

The **BTC cross-venue strategy** starts with Kalshi’s midpoint five minutes before expiry. A logistic model adjusts the midpoint’s log-odds using the gap between the midpoint and the CF estimate. A second model adds the change in Polymarket’s UP quote over 30 seconds. The order goes to Kalshi alone. The two venues can use different reference prices and opening thresholds. A simulated fill requires a delayed Kalshi offer within the original limit and a supporting trade. On 603 matched contracts from November 23–30, the Polymarket change model lost $11.43 and the baseline lost $11.03. Using the Polymarket probability level instead lost $11.37 on 673 matches. On ETH, both the level model and its control lost $9.12. [Matched BTC and ETH accounts](validation/binary.zip)

Other BTC models used strike distance, volatility, signed trade flow, spreads and quote updates. The tests compared midpoint-anchored regressions, shallow boosted trees and blends, then removed groups of predictors. Every candidate missed the cutoff, so the selected strategy held cash during the reserved week. In a separate replay, the highest-ranked candidate required an extra cent of edge and lost $0.08 on 61 fills that week. A model that dropped the CF inputs and required only enough edge to cover costs earned $3.04 on 93 fills, following a $0.34 loss during selection. [Frozen model comparison](validation/binary_models.zip)

![BTC cross-venue performance and reserved model variants](validation/binary_strategies.png)

**Market calibration** estimates payout frequencies from similarly priced contracts and shrinks estimates from small samples toward the midpoint. One BTC rule groups contracts by price decile and time of day and includes the volatility-scaled move in the perpetual since the binary opened. It earned $2.23 on 52 delayed quote matches and lost $1.56 on nine the next day. A five-asset model grouped contracts by price, asset class and time to expiry. Its November gain of $0.85 after fees became a $2.80 loss with one cent of extra cost per fill. Other models used quotes, trades, peer prices, favorite/longshot bias, settlement streaks and liquidity to predict price or order value. A ridge and boosted-tree blend lost $9.45 on June–July crypto, earned $2.73 on commodities and lost $21.19 on October crypto. [Calibration and model search](archive/2026-11/panel_results.md) · [Forecast blends](archive/2026-11/signal_universe_results.md)

![Five-asset calibration holdout before and after trading costs](archive/2026-11/panel_holdout.png)

**Gold and silver binaries** settle against Pyth. The model adjusts the Kalshi metal perpetual price by its median gap to Pyth at the last four settlements. It prices the strike using recent volatility and uncertainty in that gap. A second version uses only the latest gap. Over 63 days, the four-settlement rule lost $17.69 on 784 gold fills and $8.88 on 406 silver fills. On gold, orders that filled had worse settlement outcomes than orders that missed. [Metals pricing and fills](archive/2026-11/cross_market_results.md)

![Gold and silver binary P&L by test period](archive/2026-11/cross_market_metals.png)

## Lead–lag, order flow and passive quoting

**Lead–lag** buys a binary after a move in the underlying while its quote is still near the old price. The BTC rule required a four-basis-point move with at most a one-cent response in the midpoint. It crossed the spread after a one-second delay and crossed again to exit. The 433 round trips lost $6.03 before fees and $26.34 after fees and one extra cent per leg. Other signals used aggressive volume, bid/ask size imbalance, the depth-weighted midpoint and changes in size at the best quotes. A rule that traded against queue depletion earned $6.79 on the day used to select it and lost $7.85 on 80 trades on a separate day. [Lead–lag](archive/2026-11/holdout_results.md) · [Book signals](archive/2026-11/signal_universe_results.md)

**Passive quoting** posts a bid and an offer around the midpoint or a recent volume-weighted trade price. When both fill, the account collects the spread. A single fill leaves a position exposed to settlement. One version joined the best price on the side indicated by order-book pressure and required trades to consume the displayed queue ahead of it. In November, BTC quotes centered on the trade price earned $0.99 when both sides filled and lost $4.69 when only one filled, for a net loss of $3.70. [Maker fills and inventory](archive/2026-11/followup_results.md)

![Lead–lag trading costs and passive one-sided fills](validation/binary_microstructure.png)

## Hourly strikes, Coin Race and Fed announcements

**Hourly interpolation** uses BTC or ETH contracts that share an index and expiry with a 15-minute binary. It converts prices at the two adjacent hourly strikes to normal scores, interpolates to the binary strike and buys the side offered below its estimated value. The reverse trade estimates an hourly price from the 15-minute quote and perpetual volatility. The forward rule earned $1.73 on seven fills supported by quotes and trades in the weeks of October 26 and November 16. Separate September and October replays lost $1.98 and $5.11. The reverse trade lost $0.39 on two fills. A hedged version buys the binary and an hourly leg if their combined cost is below the minimum payout. No basket met that condition at executable offers in the November confirmation. [Hourly rules and independent samples](archive/2026-11/cross_market_results.md)

For contracts with the same expiry, the strike order determines the **payout of a complete basket**. The table gives gross dollars before entry costs and fees. Exact strike boundaries depend on the contract’s comparison and rounding rules.

| Legs bought at the same expiry | Below lower strike | Between strikes | Above upper strike |
|---|---:|---:|---:|
| Lower YES + upper NO | $1 | $2 | $1 |
| Range NO + lower YES + upper NO | $2 | $2 | $2 |
| Lower NO + upper YES | $1 | $0 | $1 |

The **vertical spread** in the first row always pays at least $1. In 20,983 minutes with comparable quotes, it never offered a one-cent surplus over that floor after fees. Adding range NO gives the second row’s $2 payout. In the confirmation period, two baskets filled completely and eleven filled partially. The 23 filled legs lost $0.10 after simulated execution costs. The **Fed announcement trade** used the first and third rows to bet on BTC or ETH finishing inside or outside strikes near ±0.5% or ±1% around the 2 p.m. Eastern release. The comparison used the prior week. No pre-release basket qualified. Across four reserved meetings, the post-release ±0.5% inside trade earned $0.51, all from incomplete baskets. [Verticals](archive/2026-11/panel_results.md) · [Range replication](archive/2026-11/followup_results.md) · [Fed events](archive/2026-11/signal_universe_results.md)

**Coin Race** pays on which of BTC, ETH, SOL, XRP and HYPE has the highest 15-minute percentage return. The forecast simulates the remaining returns jointly to account for correlation. Near expiry it can use each coin’s opening fix and the observed part of its closing average. The basket trade buys all five YES contracts, or a subset of NO contracts, when the minimum payout under the tie rules covers the price and fees on every leg. [Race forecasts and fixing tests](archive/2026-11/followup_results.md) · [Basket payoffs and ties](archive/2026-11/cross_market_results.md)

| Race strategy | Indication | Execution |
|---|---|---|
| Joint return forecast | 132 orders in 1,704 November races | 88 delayed quote matches lost $2.84. Zero orders had a confirming print. |
| Closing-fix forecast | 13 apparent trades in 117 races with complete fixes | Zero supported fills. |
| Payout-bounded basket | Four baskets across 5,400 races | Zero of the 18 indicated legs filled. |

## Basketball and weather

**NBA winner/spread dominance** buys YES on a team winning and NO on it winning by more than the stated margin. If the team loses, the second leg pays. A narrow win pays both and a win above the margin pays the first. Four of 7,711 paired quote-minutes offered a gross surplus. All four disappeared after fees. The **pregame models** used the price change from four hours to 15 minutes before tip, team strength estimated with Elo, or a market estimate adjusted for team strength, recent form and back-to-back games. The price-change rule found no fill supported by quotes and trades. Both team models lost money in spring and autumn. [Dominance](semester_nba_results.json) · [Pregame movement](validation/nba_pregame.zip) · [Team models](validation/nba_models.zip)

The afternoon **daily high temperature** rule buys contracts when the first National Weather Service climate report shows the high has crossed the strike. It allows 2°F for revisions and pays at most 97¢. Across New York and Chicago, 114 signals produced one two-sided quote. Its 99¢ offer exceeded the cap. New York’s high was later revised from 52°F to 47°F, enough to reverse the proposed side’s payout. The morning rule uses each station’s 06:00 UTC forecast and its previous 60 days of errors to estimate the chance of crossing the strike. Blending that estimate with the calibrated Kalshi midpoint earned $2.05 in June–July and lost $0.12 in August–September. The midpoint control earned $0.99 and lost $0.39 respectively. [Forecasts, strike decisions and payouts](validation/weather.zip)

![Basketball and weather signal counts, fills and net results](validation/event_strategies.png)
