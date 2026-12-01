# Kalshi trading strategies

The strongest historical result came from using eight crypto markets to time one position in the Kalshi BTC perpetual. It earned $233.58 on $1,000 over 153 days. The 15-minute contracts posed a different problem. Several models could identify a plausible price discrepancy, but the available offer often moved before the simulated order arrived.

The semester paper runner tracks BTC skew, the trend/volatility portfolio and the five-minute BTC binary comparison with independent controls. The learned portfolio publishes daily targets. Perps results below are simulated on $1,000 accounts unless another size is specified. Binary trades generally use one contract. Kalshi supplies the execution and settlement evidence. Binance transfer studies are denominated in USDT. [Results and execution assumptions](semester_results.md)

## BTC skew breadth

A coin can have more down days than up days and still have positive skew if a few rallies dwarf its usual moves. Each day, this rule measures skewness over 28 daily log returns for BTC, ETH, SOL, XRP, ADA, BCH, LTC and LINK using Binance perpetual closes. Each listed coin gets one vote by the sign of its skew. Six positive and two negative votes give a target of (6 − 2) / 8 = 50% long BTC. Two positive and six negative give 50% short. An even split calls for cash. The latest close is two UTC dates before the trade, and the order is rounded to whole Kalshi lots.

From July 1 through November 30, the position shifted from mostly long in late summer to short ahead of much of November’s decline. BTC-only skew earned $170.10. Always buying BTC at the same target size lost $166.51. The breadth rule earned $233.58 after funding, fees and execution stress, with a $99.38 maximum drawdown. Starting flat in July–August alone lost $40.52. The 14-, 21-, 28-, 35- and 42-day versions all gained in the later September–November sample, while 56 days lost. On the full history a seven-day block bootstrap put the 95% interval for the strategy’s P&L at roughly −$62 to +$562. The four frozen forward accounts track breadth, BTC-only skew, size-matched long BTC and cash. [Daily lots, fills and controls](validation/skew_extension.zip) · [Lookback checks and registration](validation/skew.zip)

![BTC skew equity and daily position](validation/skew.png)

## Price trend and implied volatility

**Price trend** trades the eight Kalshi Perps themselves. It buys each coin above its close 56 days earlier and shorts each one below. Equal-sized votes mean the basket can be long or short almost everything at once. Its BTC benchmark follows the basket’s signed dollar exposure, so a gain that simply comes from riding a broad crypto rally also accrues to the benchmark.

The original search tried 1, 3, 7, 14, 28 and 56 days. Only 56 earned positive stressed returns on the external proxy in both 2024 and 2025, and the second gain was just 5.98 USDT. The Kalshi replay contains **149 daily decisions with overlapping lookbacks**. At 00:01 UTC, the 49-, 56- and 63-day versions earned $163.61, $235.16 and −$28.48. Only 56 beat its matched BTC account across the nine lookbacks checked. At 12:01 the same 56-day rule earned $145.63 versus $210.82 for BTC. The evidence for a precise 56-day optimum is weak. [Lookbacks](validation/parameters.zip) · [Both trading clocks](validation/clock.zip)

![Eight-asset trend and benchmark excess across nine lookbacks](validation/trend.png)

**Implied volatility** takes the same directional position across the basket. A rise in Deribit’s BTC volatility index over three days makes the rule long, a fall makes it short. It bets on subsequent *price direction* after a change in option-implied risk. **Trend plus volatility** combines that signal with each coin’s trend, assigning less weight to the component with higher realized portfolio volatility over the preceding 60 days. If both point long, the coin gets a larger position. If they disagree, the orders offset before fees.

The November 1–26 flat-start replay earned $47.08 for volatility alone, $160.59 for trend alone and $77.68 for the combined portfolio, against $79.50 for its matched BTC control. Across the longer July–November run the combined portfolio lost $3.39 versus a $58.58 benchmark loss. The earlier portfolio search also tested equal weights, requiring two-thirds agreement, and adding funding carry. Seven components produced 367 portfolios, including flow, price–flow divergence, reversal and learned returns. Five combinations passed the historical period checks, all with overlapping trend and volatility exposure. None cleared the uncertainty threshold after comparing the family. [Combined rules and five finalists](archive/2026-11/signal_universe_results.md) · [November ledger](semester_perps_results.json)

![Trend plus implied volatility against matched BTC in November](semester_perps_equity.png)

## Learned returns and relative strength

The **four-model portfolio** asks whether each coin’s next-day return, after funding, will be positive. It uses trend and pullbacks, volatility and downside moves, traded volume and aggressive buying, intraday returns, and strength relative to BTC and peers. Ridge and Huber regression estimate return size, logistic regression estimates the chance of a gain, and boosted trees learn nonlinear combinations. Each casts one directional vote per coin. A seven-day half-life smooths changes in those votes. A positive smoothed vote goes long, a negative vote goes short.

The models were fitted on 2022–23 with labels that matured before validation. The daily runnable version drops two funding-history predictors whose inputs were unavailable reliably at decision time. It earned $301.15 versus $318.20 for matched BTC at midnight and $337.37 versus $289.60 at noon. Training on 2022 alone gave $99.54 at midnight, versus $527.24 using 2023 alone. A simpler seven-day ridge forecast using only price features earned $284.92 at midnight. Researchers identified it after seeing the Kalshi results. The broader search also tried individual factors, multi-signal votes, different return horizons and ranked portfolios. Of 324 rules, 100 made money on the Kalshi history and none cleared the family-adjusted lower bound against BTC. [Model data, fits and parameter checks](validation/models.zip)

**Relative strength and reversal** trade which assets lead or lag. One daily rule fades each coin’s 28-day return relative to BTC. It gained 571.08 USDT across eight other Binance assets, then lost $161.47 on Kalshi in November. A separate weekly rule estimates each altcoin’s sensitivity to BTC, subtracts that expected market move and ranks the past 28 days of residual returns. Continuation buys the top two and shorts the bottom two. Reversal swaps them. Both use BTC to offset estimated market sensitivity. Over 149 Kalshi days continuation lost $10.64 and reversal earned $105.73. Their separately traded BTC controls lost $69.56 and gained $55.99 respectively. Another test used BTC to offset the trend/volatility basket’s *net dollars*. That portfolio lost $40.05. Partial fills can leave either type of hedge incomplete. [Relative portfolios](validation/crypto_perps.zip) · [Transfer tests](validation/transfer.zip)

![Model results at two clocks and three BTC-hedged allocations](validation/model_and_relative_strategies.png)

## Weekly momentum and calendar timing

The **weekly rank trade** buys the two coins with the largest prior 28-day spot returns and shorts the two weakest, targeting $100 per leg. Other versions rank coins by which side receives funding, average the momentum and carry ranks, or reverse the momentum ranking. In 25 seven-day Kalshi cohorts, momentum earned $61.84 entering Mondays and lost $4.65 entering Wednesdays. The blended ranking earned $52.15 and $9.75, then lost 547.78 and 431.23 USDT on the corresponding independent Binance baskets. [Fixed-week cohorts](archive/2026-11/cross_market_results.md)

Execution changed which coins the portfolio actually owned. In a separate July–November rolling test, filling the entire momentum target at the quote lost $51.56. Capping the lots by the following minute’s prints gave +$97.07, of which one coin, ZEC, contributed $112.21. Waiting to observe volume *before* choosing size, then requiring fresh prints to fill the order, reduced the gain to $1.95. A simpler **BTC-or-cash** variant checked the 56-day BTC return each Monday and held BTC only if positive. It lost $23.86 in July–August and $49.23 in September–November. [Weekly positions and depth](archive/2026-11/followup_results.md) · [BTC timing](validation/venue_checks.zip)

![Weekly momentum under three execution assumptions](archive/2026-11/momentum_transfer.png)

## Funding, basis and metal pairs

Funding transfers cash between Perps longs and shorts. A positive rate pays shorts. The rate that matters is the one posted *while the position is held*. Basis is the price difference between the hedge and the contract. Both can change after entry.

| Trade | Position and reason to enter | What happened |
|---|---|---|
| Funding with no hedge | Take the receiving side of the previous published rate. One version holds to the next payment. Another enters just before the funding clock only if the last rate cleared 34 basis points of round-trip costs. | The longer holds were dominated by the underlying price move. Of 7,547 crypto payments, only one prior rate triggered the boundary rule. The next rate was zero and both trade windows had zero volume. |
| Spot–Perp carry | Buy spot and short matching Perp units. Test a funding forecast against unconditional entry. The quarterly BTC/ETH version also reserves margin and charges for tied-up capital. | Ten completed shorter holds lost $0.47, with an additional unclosed XRP spot remainder. The unconditional Kalshi/Coinbase quarter lost $49.88 after costs. |
| Perp–Perp carry | Hold opposite positions in the same coin on Kalshi and Binance to collect the rate difference. | October earned $2.94 in funding, paid $2.33 in fees and lost $0.75 as the basis moved. Total after added friction and capital cost was −$2.24. |
| Relative crypto basis | Short the Kalshi contract furthest above its own two-hour Kalshi/Binance basis and buy the cheapest relative to its history. | The largest spread after the exit-spread allowance was 22.58 basis points. The 30-basis-point entry hurdle produced zero orders. |
| Metal basis and pairs | One rule fades a metal Perp’s premium to the published Pyth fixing for five minutes. Another fades a standardized silver/gold or palladium/platinum price spread, sizing the hedge from recent returns and exiting on convergence or after five sessions. | The short-horizon gold and silver fades lost 10.53 and 11.03 basis points per entry. The November silver/gold pair lost $8.53. Palladium/platinum earned $33.94, including $22.72 from two episodes with only palladium filled. |

The related factor tests ranked coins by receiving-side carry, trend, breakout, realized risk, session and weekday returns, crowding, liquidity, price–flow disagreement and lagged macro conditions. A directional version trades each sign. A ranked version buys stronger signals and shorts weaker ones. A third explicitly equalizes long and short target dollars after applying per-coin caps. Its 14-day carry rule earned $1.79 on Kalshi. Removing its most profitable asset changed that to −$141.77. [Funding and metals](validation/venue_checks.zip) · [Spot carry](archive/2026-11/cross_market_results.md) · [Factor and venue comparisons](archive/2026-11/signal_universe_results.md)

![Funding cash flows and metal-pair results](validation/carry_and_spreads.png)

## Fifteen-minute settlement and cross-venue pricing

The **CF fair-value model** prices the probability that the official crypto index’s closing average beats the strike. Before the averaging window it projects the index path using recent volatility. During the final minute it holds the published fixes constant and projects the remaining observations. Either YES or NO can be attractive if its estimated payout clears the offer and fee. In October the pure model’s XRP trades earned $3.76. The frozen November test lost $9.86 on 193 delayed quote matches. One prospective XRP decision illustrates the fill risk. The model valued YES at 31.66¢ and placed a 26¢ paper limit. A minute later the displayed ask was 11¢. It filled in simulation and settled NO. The cheaper entry still lost 12¢ including the fee reserve. The separately fitted midpoint correction found zero fee-qualified XRP trades. A separate test compared equal-weight variance with exponential weighting over 60 one-minute returns. Only gold kept its forecast improvement on the November holdout. A late-fixing BTC rule found zero opportunities across 844 eligible contracts at its required margin and price cap. [Pricing model](../src/pricing/asian_pricer.py) · [CF and fixing tests](archive/2026-11/holdout_results.md) · [Volatility forecasts](archive/2026-11/notes.md)

The **BTC cross-venue strategy** starts with Kalshi’s midpoint five minutes before expiry. A logistic fit adjusts its log-odds using the difference from the CF model. The challenger adds the change in Polymarket’s UP quote over the preceding 30 seconds. A separate version uses the external probability level. The venues can use different reference prices and opening thresholds, so the trade is a one-lot order on Kalshi only. A historical fill needs the delayed Kalshi offer inside the original limit and a supporting trade. Over 603 matched November 23–30 contracts, quote change lost $11.43 versus $11.03 for its control. The level version lost $11.37 over 673 matches. Transferring the level signal to ETH produced the same −$9.12 as its paired control. [Matched BTC and ETH accounts](validation/binary.zip)

A broader test added features for strike distance, volatility, signed trade flow, spread, quote updates and interactions. It compared midpoint-anchored regressions, shallow boosted trees, blends and fits with one feature group removed. No candidate qualified during selection, so the reserved week’s chosen strategy stayed in cash. The leading selection model required an extra cent of edge and lost $0.08 on 61 reserve fills. The other plotted models require only enough edge to cover costs. Removing CF inputs earned $3.04 on 93 reserve fills after losing $0.34 in selection. [Frozen model comparison](validation/binary_models.zip)

![BTC cross-venue performance and reserved model variants](validation/binary_strategies.png)

**Market calibration** estimates how often contracts at similar prices actually pay out, shrinking small groups back toward the quoted probability. One BTC version groups by price decile and time of day and adds the move in its Perp since the binary opened, scaled by volatility. It earned $2.23 on 52 delayed quote matches, then lost $1.56 on nine the following day. A broader version grouped by price band, asset class and time to expiry. Its five-asset November holdout went from +$0.85 after fees to −$2.80 with one cent of extra cost per fill. Other tests learned price or realized order value from quotes, tape, peer markets, favorite/longshot bias, recent settlement streaks and liquidity. The selected blend of ridge and boosted forecasts lost $9.45 on June–July crypto, earned $2.73 on commodities and lost $21.19 on October crypto. [Calibration and model search](archive/2026-11/panel_results.md) · [Forecast blends](archive/2026-11/signal_universe_results.md)

![Five-asset calibration holdout before and after trading costs](archive/2026-11/panel_holdout.png)

**Gold and silver binaries** settle against Pyth. The model estimates the current reference price from the Kalshi metal Perp, adjusted by the median gap observed at the last four published settlements. It combines recent price volatility and uncertainty about that gap to price the actual strike. A comparison used just the latest gap. Over 63 evaluated days the four-observation rule lost $17.69 on 784 gold fills and $8.88 on 406 silver fills. For gold, signals that later filled had materially worse settlement outcomes than those that missed. [Metals pricing and fills](archive/2026-11/cross_market_results.md)

![Gold and silver binary P&L by test period](archive/2026-11/cross_market_metals.png)

## Lead–lag, order flow and passive quoting

**Lead–lag** buys the side implied by a move in the underlying while the binary quote is still near its old price. In the fast BTC test the trigger was a four-basis-point move with at most a one-cent midpoint response. The replay enters after one second and crosses back out. On 433 priced round trips it lost $6.03 before fees and $26.34 after fees and one cent of stress per leg. Related signals followed or faded aggressive volume, size imbalance, changes in the depth-weighted midpoint, and depletion or replenishment of the best quotes. The selected inverse queue-depletion rule went from +$6.79 on its development day to −$7.85 on 80 trades on a separate BTC book day. [Lead–lag](archive/2026-11/holdout_results.md) · [Book signals](archive/2026-11/signal_universe_results.md)

**Passive quoting** posts both a bid and an offer around the midpoint or around recent volume-weighted trade prices. If both fill, the account can collect the spread. If only one fills, it owns a directional bet through settlement. A queue-based variant joined the pressure-side best price and credited trades only after the initial displayed queue was consumed. The November BTC trade-price rule earned $0.99 on two-sided fills and lost $4.69 on one-sided fills. That asymmetry turned spread capture into a $3.70 loss. [Maker fills and inventory](archive/2026-11/followup_results.md)

![Lead–lag trading costs and passive one-sided fills](validation/binary_microstructure.png)

## Hourly strikes, Coin Race and Fed announcements

An hourly BTC or ETH contract can settle on the same index and at the same time as a 15-minute binary. **Hourly interpolation** converts the two neighboring hourly strike probabilities to a normal-probability scale, interpolates to the binary’s strike and trades the side its own book prices cheaply. The reverse version starts from the 15-minute probability and Perp volatility to estimate the hourly price. The forward rule earned $1.73 on seven quote-and-print-supported fills in two test weeks, then lost $1.98 and $5.11 in separate September and October replays. The reverse rule lost $0.39 on two fills. A covered version pairs the 15-minute order with an hourly hedge when their combined price leaves a guaranteed margin. No all-crossing covered basket qualified in the November confirmation. [Hourly rules and independent samples](archive/2026-11/cross_market_results.md)

Other trades rely on **settlement relationships**. The table shows gross payouts per complete basket, before purchase prices and fees. The price regions illustrate settlements clear of a boundary. Replays used the actual strike precision and contract terms.

| Legs bought at the same expiry | Below lower strike | Between strikes | Above upper strike |
|---|---:|---:|---:|
| Lower YES + upper NO | $1 | $2 | $1 |
| Range NO + lower YES + upper NO | $2 | $2 | $2 |
| Lower NO + upper YES | $1 | $0 | $1 |

The first row is a **vertical spread**. In 20,983 comparable event-minutes there was no one-cent surplus over its minimum payout after fees. The second buys a range contract and both threshold hedges. In confirmation it produced two complete baskets and eleven partial ones. The 23 legs together lost $0.10 after stress. The **Fed announcement** study traded the first or third row as an inside- or outside-band bet around the 2 p.m. Eastern release, using BTC or ETH strikes near ±0.5% or ±1% and a prior-week control. No pre-release basket qualified. Across four reserved meetings after release, the ±0.5% inside rule earned $0.51 on partial fills and completed zero baskets. [Verticals](archive/2026-11/panel_results.md) · [Range replication](archive/2026-11/followup_results.md) · [Fed events](archive/2026-11/signal_universe_results.md)

**Coin Race** pays on which of BTC, ETH, SOL, XRP and HYPE posts the best 15-minute percentage return. The directional model simulates their remaining returns jointly so that correlated coins can rise together. The late-fixing version uses the opening fixes and the already observed part of each coin’s closing average. A separate basket buys all five YES contracts, or a subset of NO contracts, if even the worst permitted tie payout covers every leg and its costs. [Race forecasts and fixing tests](archive/2026-11/followup_results.md) · [Basket payoffs and ties](archive/2026-11/cross_market_results.md)

| Race strategy | Indication | Execution |
|---|---|---|
| Joint return forecast | 132 orders in 1,704 November races | 88 delayed quote matches lost $2.84. Zero orders had a confirming print. |
| Closing-fix forecast | 13 apparent trades in 117 races with complete fixes | Zero supported fills. |
| Payout-bounded basket | Four baskets across 5,400 races | Zero of the 18 indicated legs filled. |

## Basketball and weather

**NBA winner/spread dominance** buys YES on a team winning and NO on that team winning by more than a positive margin. A loss pays the second leg, a narrow win pays both, and a big win pays the first. Four of 7,711 paired quote-minutes offered a gross discrepancy. Fees erased all four. The **pregame forecasts** estimated win probability three ways. One used the move from four hours to 15 minutes before tip. A second used team strength inferred from earlier results with Elo. A third adjusted the market estimate using team strength, recent form and back-to-back rest. The drift model got no supported fill. Both team models lost in spring and autumn. [Dominance](semester_nba_results.json) · [Pregame movement](validation/nba_pregame.zip) · [Team models](validation/nba_models.zip)

**Daily high temperature** used two different information times. In the afternoon, a reported high can already have crossed a strike. The rule waits for the first NWS climate report, allows two degrees for revision and caps the purchase price at 97¢. Across New York and Chicago, 114 signals produced one two-sided offer at 99¢. That proposed side eventually lost when New York’s high was revised from 52°F to 47°F. In the morning, the rule uses each station’s 06:00 UTC forecast and its preceding 60 days of forecast errors to estimate a distribution of possible highs. It combines the resulting strike probability with a calibrated Kalshi midpoint. It earned $2.05 in June–July and lost $0.12 in August–September, versus +$0.99 and −$0.39 for the market-only control. [Forecasts, strike decisions and payouts](validation/weather.zip)

![Basketball and weather signal counts, fills and net results](validation/event_strategies.png)
