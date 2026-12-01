# Kalshi strategy results

## BTC skew breadth

Each day, calculate the sample skewness of 28 daily log returns from Binance USD-M perpetual closes for each listed coin among BTC, ETH, SOL, XRP, ADA, BCH, LTC and LINK. Average the signs. Six positive and two negative skews, for example, target a 50% long position in the Kalshi BTC Perp. Negative breadth takes a short position. The signal needs 29 consecutive closes, ends two calendar days before trading and rounds toward zero to whole contracts. One account always goes long with the same target magnitude. Another uses only BTC’s own skew.

One $1,000 account trading continuously from July 1 through November 30 earned **$233.58**. It paid $16.59 in modeled fees, $6.91 in extra execution costs and $10.48 in funding. Maximum drawdown was $99.38. BTC-only skew earned $170.10, matched-size long BTC lost $166.51 and cash earned $0. A seven-day block bootstrap put the descriptive 95% interval for strategy P&L at −$62 to +$562. The strategy emerged from research on these dates. [All 153 daily decisions and final liquidation](validation/skew_extension.zip)

![Uninterrupted BTC skew equity, both controls and actual positions held](validation/skew.png)

| $1,000 account | July–August, 00:01 UTC | September 1–November 26, 00:01 UTC | Same later dates, 12:01 UTC |
| --- | ---: | ---: | ---: |
| 28-day skew breadth | −$40.52 | +$258.88 | +$251.18 |
| Long at matched magnitude | +$74.31 | −$219.58 | −$196.30 |

Each period starts flat and includes the cost of selling out. The rule emerged from a larger search, and November supplied most of its gain. In the later sample, the 14-, 21-, 28-, 35-, 42- and 56-day versions earned $230.53, $230.39, $258.88, $261.37, $203.94 and −$74.83 at midnight. Averaging 21/28/35 days earned $253.05. BTC-only skew earned $356.13 at midnight. Restricting fills to 25% of printed lots and doubling total cost to 34 basis points per fill left breadth at $248.81. On Binance, four separately started years from 2022–25 each finished positive, but the combined result lagged full long BTC. The confidence interval against cash includes zero. With a fresh start November 27–30, the four-day extension earned $11.49 versus −$20.06 for matched-size long BTC and +$14.23 for BTC-only skew. Those four dates followed the skew selection sample and had appeared in earlier timing and funding studies. Four prospective accounts start December 2. [Skew replay and prospective registration](validation/skew.zip)

## Price trend and machine learning

**Price trend** takes the sign of each coin’s 56-day return. The original lookback grid was 1, 3, 7, 14, 28 and 56 days. Only 56 earned positive stressed P&L in both validation years, and its 2025 gain was just 5.98 USDT. On Kalshi it earned $235.16 after $11.70 in fees, $4.87 in added costs and $10.53 in funding paid. The test covered 149 calendar days with overlapping signals. At midnight, the 49-, 56- and 63-day rules earned $163.61, $235.16 and −$28.48. Only 56 beat its exposure-matched BTC account. Peak-to-trough drawdown was $199.23. Moving the execution from 00:01 to 12:01 UTC lowered net to $145.63 versus $210.82 for matched BTC. [Lookback, lag, frequency, volume and fee checks](validation/parameters.zip) · [Independent clock replay](validation/clock.zip)

![Trend P&L and all nine lookbacks against an independently traded BTC benchmark](validation/trend.png)

**The learned portfolio** combines a ridge regression, logistic regression, robust linear regression and boosted trees. A daily vote combines their predicted directions and smooths them with a seven-day half-life. The original fits used 2022–23 data. The search tested 49 price, volatility, liquidity, flow and cross-asset features across 324 rules and 305 distinct target paths. Eighteen earned positive modeled P&L in both 2024 and 2025. On Kalshi, 100 earned positive net and none had a positive family-adjusted lower bound against matched BTC.

The best learned rule by the weaker of its two validation years earned $443.87 on Kalshi versus $405.00 for matched BTC. Two predictors used funding data that the local runner cannot reliably obtain each day. Refit without them, the daily-data model earned $301.15 versus $318.20 at midnight and $337.37 versus $289.60 at noon. The midnight result also depended on fitting choices. Training on 2022 alone earned $99.54, training on 2023 alone earned $527.24, and three times stronger regularization earned $351.53. The original specification stays fixed. On eight different altcoins it lost in 2024 and gained in 2025. The `model` command runs this reproducible daily-data version. All Binance validation figures use a modeled execution proxy. [Model inputs, ablations and results](validation/models.zip)

## 15-minute contracts and other markets

The BTC logistic model combines Kalshi’s midpoint and a CF-based probability of finishing above the strike. Adding 30-second Polymarket quote movement earned $1.52 versus $1.55 for baseline in the first three-day holdout. Over the next eight days it lost $11.43 versus $11.03 on 603 matched contracts. The subsequent probability-level variant lost $11.37 on 673 matches. The Kalshi-only model over all available BTC contracts bought NO on all 290 fills and lost $13.39. [BTC and ETH ledgers](validation/binary.zip) · [Binary parameter tests](validation/binary_parameters.zip)

An earlier-November BTC study tested 36 predictors across 12 model and control families at three cost hurdles. It had 174 training and 114 selection contracts. Only 249 of 336 scheduled contracts in the reserved November 9–15 week had matched inputs. The predeclared selection rule stayed in cash. Its strongest rejected model lost $0.08 on 61 reserved fills. Removing the CF features earned $3.04 on 93 reserved fills, after losing $0.34 in selection. [Frozen models, reserve decisions and execution delays](validation/binary_models.zip)

| Additional test | Finding after execution costs |
| --- | --- |
| Gold/silver Perps mean reversion and crypto funding capture | Gold/silver lost $8.53 in November. Of 7,547 crypto funding payments, only one lagged signal exceeded round-trip costs. Both trade windows had zero volume. [Venue checks](validation/venue_checks.zip) |
| Daily high temperature in New York and Chicago | The afternoon rule found zero fills. A morning forecast model lost $0.12 on 19 holdout fills. [Weather replay](validation/weather.zip) |
| NBA winners and spreads | No qualifying winner/spread pairs across 7,711 paired minutes. Two team-strength models lost in both later periods. [Pregame market calibration](validation/nba_pregame.zip) · [Elo and rest models](validation/nba_models.zip) |

## Execution and forward evidence

Perps accounts pay 12 basis points per fill plus a discretionary 5-basis-point stress and actual funding. The $1,000 gross target, $250 per-coin limit for baskets, 00:01 clock, two-day lag, smoothing horizons and block lengths are research choices. Price drift can take holdings above their entry cap. Historical quote sizes are unknown. Binary orders pay the applicable quadratic fee plus 1¢ stress and retain their original cap through an execution delay. [Kalshi fee schedule](https://kalshi.com/docs/kalshi-fee-schedule.pdf) · [Funding mechanics](https://help.kalshi.com/en/articles/15357613-how-funding-works)

In a separate December 1 daytime paper run, both 15-minute BTC models missed one depth limit and abstained twice. The trend basket lost $0.21 versus $0.36 lost by its BTC control. Trend plus volatility lost $0.024 versus $0.022 lost by its control. One SOL lot needed a second liquidation window. All accounts closed, and 1,082 public trades were independently rechecked. This 35-minute test exercised the execution path outside the registered daily schedule. [Timestamped paper fills and settlements](validation/live_sample.json)

The original trend/volatility and BTC binary comparisons have separate flat confirmation accounts from December 30 through February 23. Promotion requires positive stressed net and benchmark excess, a positive adjusted seven-day-block lower bound, sufficient capture and terminal settlement. Skew breadth is a separately registered exploratory study. Only genuine timestamped observations enter the paper accounts. [Original selection and previous studies](archive/2026-11/signal_universe_results.md)
