# Strategy research: results (17 Dec 2026)

**Short version:**
- **Round 1:** none of the intraday stock ideas beats trading costs on NSE F&O stocks, including the
  app's own order-block setup. A trailing or breakeven stop doesn't fix that: on the order-block setup
  it makes results slightly worse.
- **Round 2** (published research): two small edges survive held-out data:
  - 12-1 momentum on liquid F&O stocks, rebalanced monthly;
  - noise-area intraday momentum on NIFTY futures.

  Both are slight and uncertain; details at the end. Nothing here is investment advice.

## Data and method

- 3-minute candles for 218 F&O stocks plus NIFTY and BANKNIFTY, 15 Dec 2025 → 15 Dec 2026
  (247 sessions), from Upstox.
- **Train:** 176 sessions before 1 Sep 2026. **Test:** 71 sessions from 1 Sep, held back and used
  only to check the earlier filter. No strategy did well enough on train to earn a test run.
- **Costs:** 0.05% of the trade's value per round trip (brokerage, STT, exchange, GST, stamp for a
  typical intraday trade), plus 0.02% slippage for each market fill (stop entries, stop exits,
  square-off). Limit entries and targets have no slippage.
- **Fills:**
  - Conservative: when a bar touches both the stop and the target, the stop counts.
  - Breakouts enter at the next bar's open after a 3-minute close beyond the level.
  - Everything is squared off at 15:18.
- Results are in R, the amount risked per trade. "Gross" means before costs.

## What was tested (training period)

| Idea | Best variant | Gross | Net, after costs |
|---|---|---|---|
| Order-block first retest (the app's setup), 1.5R target | with VWAP, before 14:30 | +0.05R | **−0.23R**, 0/9 months up |
| Same, with breakeven or trailing stops (8 variants) | — | — | −0.25R to −0.28R |
| Opening-range breakout (6 and 15 min), range or ATR stop | top-10 by early volume | ≈ 0 to +0.07R | −0.01R to −0.38R |
| "Stocks in play" ORB (top-20 relative volume, 10% ATR stop) | trail 3 ATR | +0.07R | −0.26R |
| Prior-day high/low break (3 stop sizes) | 0.5 ATR stop | ≈ 0 | −0.07R |
| Prior-day high/low failed-break fade | — | ≈ 0 | −0.18R |
| VWAP pullback in trending stocks | — | not measured | −0.29R to −0.42R |
| Gap and go (≥2% gap) | 1.5R target | not measured | +0.02R (t = 0.5, noise) |
| Gap fade | — | not measured | −0.12R to −0.2R |
| Relative-strength momentum (top/bottom 5–10 at 10:00, 10:30, 11:30) | short weakest 5 at 10:30 | +0.18R | +0.05R (t = 0.8, noise) |
| NIFTY / BANKNIFTY: first half-hour predicts last half-hour | — | +0.02% a day | t = 1.1, below index-futures cost |

672 strategy, filter and exit combinations were tested on the training period. With that many,
chance alone would make several look good (t > 2). The best reached t = 0.85, so none was taken
further.

## Why the order-block setup loses

The setup does have a small, consistent gross edge of about +0.05R a trade, in both train and test.
But its stops are very tight: the median stop is about 0.2% of price. Costs are a percentage of
price, so in R they are large.

| Stop distance | Share of trades | Gross | Net |
|---|---|---|---|
| under 0.3% | 68% | +0.06R | −0.28R |
| 0.3–0.5% | 25% | +0.05R | −0.12R |
| 0.5–0.75% | 6% | +0.04R | −0.07R |
| 0.75–1% | 1% | +0.07R | −0.01R |

Wider stops lose less, but no bucket is positive after costs in both periods.

## Trailing and breakeven stops

Order-block retests, training period, 1.5R target:

- 51% of trades reached +1R. Of those, **80% went on to hit the target**, 17% reversed to a full
  stop and 3% were squared off.
- **Breakeven at +1R:**
  - It rescued 5,939 trades that would have been full losses (+5,714R).
  - It also scratched 4,522 trades that would have reached the target (−6,780R).
  - Net: **−0.017R a trade.**
- **Breakeven at +0.75R:** −0.027R a trade.
- **Trail 1R after +1R:** −0.021R a trade.

Winners that turn into losers are real and painful to watch: BSE on 17 Dec went from +1.5R to a
full stop. But they're the minority, and the trades a tighter stop scratches are worth more. The
Auto Paper page has the controls ("Protect open profit"), off by default.

## The earlier "bearish + VWAP + before 12:30 + stop ≥ 0.4% + 3R" filter

It was found on Sep–Dec 2026 (+0.12R a trade there). The new data gives eight earlier months it
had never seen:

- Dec 2025 – Aug 2026: **−0.18R a trade, 0 of 9 months positive**.

It was a falling-market effect, not an edge.

## Reproduce

```
.venv/bin/python -m research.fetch            # ~40 min, resumable
.venv/bin/python -m research.run ob|orb|orb_mkt|vwap|gap|pdhl
.venv/bin/python -m research.explore rs
.venv/bin/python -m research.explore2 orb|pdhl
```
Add `--test` to show the held-out period. Outputs from this run are in `data/research/out/`.

Known gap: NIFTY/BANKNIFTY candles stop on 17 Sep 2026 (the 90-day cache has stocks only), so the
NIFTY-direction filter has little data in the test period.

---

# Round 2: ideas from published research (17 Dec 2026)

Each idea comes from a paper, not from searching our data, and its settings are the paper's (plus a
few neighbours to check robustness). Same rules as before: train first, the held-out period once.

## Index intraday (NIFTY / BANKNIFTY 3-minute bars, Jan 2022 – Dec 2026; train 2022–24, test 2025–26)

Traded as index futures. Actual NIFTY-futures charges are about 0.03% of value per round trip:
- STT 0.02% on the sell side;
- exchange, stamp duty and GST, about 0.008%;
- flat brokerage, under 0.005% on one lot.

**Noise-area momentum** (Zarattini, Aziz & Barbon 2024, *Beat the Market*): the band is the average
move from the open at each minute over the last 14 days. Go with a break of the band, checked every
30 minutes; flat at the close.

| NIFTY, 1× notional | Gross train | Gross test | Net 0.03% train | Net 0.03% test |
|---|---|---|---|---|
| exit back inside band | +0.030%/day (t 2.3) | +0.019% (t 1.3) | +0.005% (t 0.4) | −0.008% (t −0.5) |
| hold to close | +0.020% (t 1.2) | +0.033% (t 1.9) | +0.003% (t 0.2) | +0.015% (t 0.9) |
| **flip only on opposite band** | +0.028% (t 1.7) | +0.034% (t 2.0) | **+0.010% (t 0.6)** | **+0.015% (t 0.9)** |

- **Gross effect:** it is real on NIFTY. It's positive at all 9 neighbouring settings (lookback 10/14/20
  days × checks every 15/30/45 min, gross t 1.1–2.9) and in both periods.
- **After costs it is slight:** the flip version made +14% of notional over 2022–26 (about +3% a year),
  with an 11% max drawdown.
  - It traded on 59% of days, 0.6 round trips a day, and 52% of trading days were up.
  - 2023 was a losing year.
- **BANKNIFTY:** about zero after costs.
- **Single stocks (checked 21 Dec 2026):** no edge. The test covered all 218 F&O stocks, flip mode, on 3-minute bars
  from Jan to Sep 2026 (173 sessions).
  - Before costs, the equal-weight basket made −0.007%/day (t −0.3). 91 of 218 stocks were positive, and
    5 had t > 2, about what luck alone gives.
  - After stock-futures costs (0.10% a round trip, 0.65 round trips a day), the basket lost 0.07%/day,
    and 176 of 218 stocks lost money.
  - Even with NIFTY's long-run gross edge (+0.03%/day), stock costs would wipe it out.
  - NIFTY over the same short window was also flat (+0.010% gross), so the window alone settles nothing;
    the cost gap does.
- **Only the day's top/bottom 20 movers (checked 21 Dec 2026):** no better.
  - Setup: ranked live at each check by the move from the prior close; long top-20 names above their band,
    short bottom-20 names below theirs; flip rule, flat at 15:18.
  - Data: full year of 3-minute bars (Jan–Dec 2026, 232 days), 15,218 trades.
  - Result: gross +0.012% a trade, against 0.09% costs, so −0.078% a trade (day-level t −3.6). It lost in both
    halves of the year, on the long side and the short side, and at top 10 and top 30 too.
  - All stocks with no filter grossed +0.024% a trade, so the filter doesn't help.
  - Plain "long top 20 / short bottom 20 at 09:45 or 10:15, hold to close" also lost (−0.08 to −0.10% a trade),
    matching round 1's relative-strength result.
- **Caveats:** cash-index prices stand in for futures, and fills are at 3-minute closes.

**First half-hour predicts the last half-hour** (Gao, Han, Li & Zhou 2018, JFE): absent in India.
It's about 0.00% a day before costs in both periods, and −0.04% a day after. Don't use.

## Swing and daily ideas (daily candles Jan 2015 – Dec 2026, 218 F&O stocks; train 2015–22, test 2023–26)

**How these are measured:**
- **Results are excess returns:** what the idea earned minus an equal-weighted basket of the same
  stocks over the same days, so market drift doesn't count as edge.
- **Costs:**
  - stock futures: 0.10% per round trip, plus one more round trip for each month held (roll);
  - holding shares: 0.25% per round trip;
  - index futures: 0.04%.

| Idea (source) | Train excess | Test excess | Verdict |
|---|---|---|---|
| **12-1 momentum, top 20, monthly** (Jegadeesh & Titman) — point-in-time liquid universe | **+0.83%/month (t 2.5)** | **+0.94%/month (t 1.7), 3 of 4 years** | **slight edge, see caveats** |
| same, today's F&O list (survivor-biased) | +1.29%/mo (t 4.0) | +1.64%/mo (t 3.0) | inflated |
| NSE-style 6m+12m vol-adjusted momentum, liquid universe | +1.12%/mo (t 3.1) | +0.51%/mo (t 1.1) | weaker |
| 1-week reversal (Jegadeesh 1990, Lehmann 1990) | ≈ 0 after costs | — | no |
| 1-month reversal | +0.45%/mo (t 1.0) | — | no |
| 20 / 55 / 252-day breakouts, turtle or 3-ATR exits, long and short | −0.6% to +0.1% per trade | — | no (long breakouts *lag* the basket) |
| RSI-2 pullbacks above the 200-day average (Connors) | +0.13 to +0.28% per trade (t 3–5) | **−0.03 to 0.00% (t ≈ 0)** | failed out of sample: its profit was market drift |
| NIFTY overnight drift (close → open) | +0.13%/day on official prices | +0.037%/day with tradable prices in 2022–26, ≈ 0 in 2026 | not tradable: the futures premium shrinks overnight |
| Overnight-gap reversal in high-attention stocks (Berkman et al.) | looked like Sharpe 9–12 | 2026: −5% for the year | needs fills at the exact auction price; entering at 09:18 loses; faded to zero |

**Momentum details** (12-1 return; top 20 of the 150 most-traded stocks at the time; equal weight; monthly):
- **Neighbouring settings:** top 10 and top 30 also beat the basket in both periods.
- **Among only the 100 most-traded stocks** it didn't work in 2016–22 (+0.1%/mo); it did in 2023–26
  (+0.7%/mo).
- **Bad years:** 2025 lost against the basket in most versions (12-1: −5 to −7%; NSE-style: −10 to −23%).
- **Absolute return** (price only, after costs, on a survivor-biased list): +33% a year in 2023–26
  against NIFTY's +9.8%. Read that as "strongly ahead" rather than as an achievable number.
- **Caveats:**
  - survivorship: delisted and dropped stocks are missing;
  - 2023–24 was a very strong momentum market;
  - deep crashes are typical of momentum.

**Bugs and artifacts caught along the way:**
- **Short-return formula:** it overstated every short, and fixing it removed a fake "+1.7% short
  breakout edge".
- **Opening-auction artifact:** it was behind the gap reversal.
- **Overnight-drift measurement:** the official close and open aren't prices you can trade at.

## Round 2 bottom line

About 150 variants were tested in this round, and about 820 across both rounds. Two published effects
survive the held-out years, both small:

1. **12-1 momentum on liquid F&O stocks, rebalanced monthly:** about +0.9% a month over an equal-weight
   basket. This is position trading, not intraday.
2. **Noise-area momentum on NIFTY futures:** about +3% a year on the contract's value after costs.

Neither is statistically strong (t of about 1–2.5 per period), and both depend on costs staying where
they're modelled. Nothing here is investment advice.

---

# Round 3: stops on the intraday strategies (22 Dec 2026)

Why: a NIFTY short was about ₹6,000 up at midday and back to a loss by 15:18, because the strategy only
exited on a reversal or at the close.

```
.venv/bin/python -m research.index_stops [--early]
.venv/bin/python -m research.movers_stops
.venv/bin/python -m research.index_lock [--fetch]
```

Distances are in units of the average daily range (high − low) of the last 14 sessions, about 1.05% for NIFTY
in December 2026. Stops are checked inside each 3-minute bar. After a stop there is no new trade in that
direction until the next day.

## NIFTY noise-area (Jan 2022 – Dec 2026, 1,211 days, net of costs)

80 exits were compared: fixed stops, trailing stops, trails that start after a gain, keeping a share of the
best profit, and targets. Chosen on 2022–24, checked on 2025–26. The table is re-run on 1-minute bars with
the harsher fill order and 0.01% extra slippage on a stop.

| Exit | Train, %/day | Test, %/day | Per year | Max drawdown | Worst day |
|---|---|---|---|---|---|
| none (reversal or 15:18) | +0.0078 | +0.0117 | +2.3% | 11.2% | −3.24% |
| **trail 0.5 × range** | **+0.0148** | **+0.0137** | **+3.6%** | **6.0%** | **−1.00%** |
| same, tightened to 0.25 once 0.6 ahead | +0.0138 | +0.0110 | +3.2% | 6.1% | −1.00% |

- **The risk cut is the solid part.** Drawdown was lower at every trail from 0.3 to 0.8, and the worst day
  shrinks by construction.
- **The extra return is not proven.** The paired difference has t below 1, and 0.5 was the best of many settings
  (0.4–0.6 gave about +2.4% to +4.1% a year on 3-minute bars before slippage).
- Tightening the stop once a trade is well ahead costs little if it starts late (see the lock section).
- At this distance, allowing a new trade in the same direction after a stop was worse than waiting for the next day.

## Top/bottom-10 movers (Jan – Dec 2026, 230 days, net of costs)

| Trail | %/day, slot refilled | %/day, not refilled |
|---|---|---|
| none | −0.076 | |
| 0.5 × range | −0.151 (−0.116) | −0.087 (−0.067) |
| 1.0 × range | −0.110 (−0.097) | −0.093 (−0.081) |
| 2.0 × range | −0.085 (−0.085) | −0.084 (−0.084) |

In brackets: the kinder fill order. No version was profitable and most lost more than having no stop, so the
movers keep none.

## Profit lock on NIFTY (1-minute bars, ₹10 lakh position)

On top of the trailing stop: from a net profit of X, the stop also keeps a share of the best net profit.
Rupees a year, harsher fill order (kinder in brackets). Without a lock: +36,000.

| Lock starts at | keep 50% | keep 40% | keep 30% |
|---|---|---|---|
| ₹1,000 | −58,600 (−22,400) | −52,000 (−13,300) | −36,000 (−6,700) |
| **₹2,000** | −7,600 (+4,300) | **+7,700 (+13,700)** | +12,000 (+14,700) |
| ₹3,000 | +18,200 (+21,000) | +25,000 (+26,800) | +24,900 (+26,500) |
| ₹4,000 | +28,200 (+29,900) | +29,800 (+31,800) | +29,300 (+29,300) |
| ₹6,000 | +33,400 (+33,400) | +32,200 (+32,200) | +33,700 (+33,700) |

- **In use since 22 Dec 2026, by choice, not on evidence:** from ₹2,000, keep 40%. It wins 62% of trades instead
  of 46%, but cuts the good days short. With it the strategy no longer passes the engine's test (score about −0.5).
- Tightening the trail instead of locking a share did better: 0.25 × range from ₹6,000 made +33,200, and
  0.35 × range from ₹2,000 made +27,800 (best of 20 settings tried, so expect a little less).
- Fill order matters for tight stops. On 3-minute bars the harsher order made this lock look like −23,700 a year;
  on 1-minute bars it is +7,700 to +13,700. The engine's 3-minute backtest therefore counts a stop moved within
  a bar as hit only if the bar closed beyond it (+13,300).

Correction: the first version of this round filled a stop that moved and was hit within one bar at the bar's
open. That understated tight stops, on NIFTY and the movers; the figures above are the corrected ones.
