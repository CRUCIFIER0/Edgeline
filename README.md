<div align="center">

# Edgeline

**Find out whether a strategy really has an edge before you trade it.**

A local terminal for NSE F&O stocks, fed by your own Upstox account: live order flow and order
blocks, stock charts, a market X-Ray, paper trading, and a strategy engine that backtests, scores
and paper-trades strategies, then follows only the one with a proven edge.

![Python 3.12](https://img.shields.io/badge/python-3.12-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![Upstox data](https://img.shields.io/badge/data-Upstox-6E3FF3)
![Paper trading only](https://img.shields.io/badge/trading-paper%20only-orange)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

<img src="docs/screenshots/terminal.jpg" alt="Edgeline terminal: all 218 F&O stocks since 09:15, funnelled into the strongest bullish and bearish order-block setups" width="100%">

</div>

> [!WARNING]
> An educational, personal project. Everything is **paper trading**: nothing places real orders, and
> nothing here is investment advice. Backtests are historical simulations with assumed costs and
> can be wrong. No market data is included; the app downloads it with your own Upstox token, for
> your own use.

## Contents

- [Features](#features)
- [Quick start](#quick-start)
- [How the strategy engine decides](#how-the-strategy-engine-decides)
- [What the research found](#what-the-research-found)
- [Project layout](#project-layout)
- [Data, privacy and limits](#data-privacy-and-limits)
- [License](#license)

## Features

### Live order-flow terminal

<table>
<tr>
<td width="62%" valign="top">

`/app/orderblock` follows every F&O stock from 09:15:

- **Funnel:** the whole market's paths since the open narrow down to the strongest bullish and
  bearish stocks.
- **Five order-flow checks** per stock: price vs VWAP, price vs POC, buy %, CVD and book imbalance.
- **Futures OI build-up:** long build-up, short build-up, short covering, long unwinding.
- **Order-block tickets:** the zone, reference levels and risk:reward for each top stock.

Live prices come over Upstox's WebSocket feed, with REST polling as a fallback. On a phone the
same data folds into a stacked layout (right).

Click any stock to open its chart; ⌘/Ctrl-click opens it in Upstox.

</td>
<td width="38%" valign="top" align="center">
<img src="docs/screenshots/mobile.jpg" alt="Phone layout: market strip, top setups and sectors" width="260">
</td>
</tr>
</table>

### Stock chart with order blocks

`/app/stock/SYMBOL` shows the session's candles (1, 3, 5 or 15 minutes) with:
- every order block found today, tested or not;
- the suggested zone, with entry, stop, targets and position size from your risk;
- the setup checked against the backtested rules.

From here you can open a prefilled paper trade or log the trade in your journal.

<img src="docs/screenshots/chart.jpg" alt="CUB chart: bearish order block in zone, sell-limit plan with stop and targets, rule checks" width="100%">

### Market X-Ray

`/app/xray` sums up the market:
- **Tone:** one line on how the day is going.
- **Indices:** NIFTY and Bank NIFTY against their first 15 minutes.
- **Breadth** through the day, and **sectors**.
- **Opening gaps,** each marked holding, fading or filled.
- **15-minute range breaks, futures OI build-up,** and the setups the alerts would fire on.
- **Movers** and **turnover.**

<img src="docs/screenshots/market-xray.jpg" alt="Market X-Ray: market tone, NIFTY and Bank NIFTY, breadth, sectors, gaps, range breaks, OI build-up" width="100%">

### Strategy engine

`/app/engine` keeps every candidate strategy under test at once. Each one gets:
- a **backtest** on up to 10 years of Upstox data, re-run after every close, with the same costs
  its live book pays;
- a **live paper book** that trades it in real time;
- a **score**: the yearly edge over its benchmark that the engine is confident of.

The engine follows the best score above zero, or holds cash when nothing qualifies.

| Candidate | Style | Traded as |
|---|---|---|
| 12-1 momentum | swing, monthly | shares |
| RSI-2 pullback | swing | stock futures |
| 55-day breakout, 3×ATR trailing stop | swing | stock futures |
| NIFTY noise-area momentum (Zarattini, Aziz & Barbon, 2024), trailing stop | intraday | index futures |
| Top/bottom-10 movers (the noise-area rule on single stocks) | intraday | stock futures |
| Order-block retest | intraday | judged on Auto Paper's live results |

<img src="docs/screenshots/strategy-engine.jpg" alt="Strategy engine: leaderboard with score, alpha, t, beta, return, drawdown; paper books; decision log" width="100%">

### Auto Paper

`/app/auto` is a paper account that trades by itself, in one of two modes:
- **Follow the engine:** it copies the engine's pick (and any strategies you tick under *Also
  copy*) at live prices, sized to its own equity.
- **Order-block alerts:** it paper-trades every alert. Each trade gets a limit order at the block,
  a stop at invalidation and a target in R. You set the risk per trade, the daily loss stop, and
  optional breakeven and trailing stops.

A robot log records every decision and the reason for it.

<img src="docs/screenshots/auto-paper.jpg" alt="Auto Paper: equity, P&L by suggestion type and day, rules, robot log" width="100%">

### Trade journal and paper trading

- **`/app/journal`:** every trade saves a snapshot of the setup at entry: flow, order block and
  rule checks. You then see win rate, R, profit factor and an equity curve, and which setups work
  for you.
- **`/app/paper`:** manual paper orders, market or limit with a stop and target, filled against live
  prices. It uses 5× intraday margin and squares off at 15:20.

<img src="docs/screenshots/journal.jpg" alt="Trade journal: stats, equity curve, closed trades with the setup at entry" width="100%">

### Edge report

`/app/edge` checks each order-block rule week by week on a 90-day, 3-minute backtest of the F&O list.
Each rule is marked as holding, fading, weakening, no edge or unclear. The page also tracks what
price did after every live alert.

<img src="docs/screenshots/edge-report.jpg" alt="Edge report: order-block rules over time with met vs broken win rates, live alert outcomes" width="100%">

## Quick start

You need Python 3.12 and a free [Upstox](https://upstox.com) account.

```bash
git clone https://github.com/CRUCIFIER0/Edgeline.git
cd Edgeline
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env        # then paste your Upstox token into it
.venv/bin/uvicorn app.main:app --port 8000
```

Open http://localhost:8000.

**Upstox token:** go to [account.upstox.com/developer/apps](https://account.upstox.com/developer/apps),
open Analytics and generate a token. It's read-only and valid for a year. Put it in `.env` as
`UPSTOX_ACCESS_TOKEN`, or save it later on the Settings page.

**First runs:**
- **Terminal:** each day's first start downloads every stock's 1-minute candles (about 2 minutes).
  Restarts the same day use a cache.
- **Strategy engine:** its first start downloads about 10 years of daily candles and NIFTY 3-minute
  bars (a few minutes, well within Upstox's limits). After that it tops up after each close.

**During market hours,** keep the server running from before 09:15 until after 15:35, so the intraday
strategies catch every half-hourly check and the end-of-day update runs.

## How the strategy engine decides

1. **Backtest:** every candidate is backtested with realistic costs:
   - shares 0.25% per round trip;
   - stock futures 0.10%, plus a roll each month;
   - NIFTY futures about 0.035%.
2. **Benchmark:** each candidate is compared with an equal-weight F&O basket (stock strategies) or
   NIFTY (index strategies). Beta to the benchmark is removed, so market drift doesn't count as edge.
3. **Score ("cautious alpha"):** the yearly alpha the engine is sure of at the chosen confidence:
   `(mean alpha − z × standard error) × 250`. A big, steady, long-tested edge scores high; a short or
   lucky-looking one scores low.
4. **Pick:** the highest score above zero with at least a year of evidence. If nothing qualifies, the
   engine holds cash. Picks are reviewed after each month's last session and change only if the
   challenger wins by the switch margin.

Confidence (80/90/95%), evidence window (3/5/10 years) and switch margin are settings on the page.

## What the research found

All of it is in [`research/RESULTS.md`](research/RESULTS.md): train/test splits, costs included,
NSE F&O data from Upstox. In short, most ideas don't survive costs:

| Idea | Result after costs |
|---|---|
| Order-block first retest (the terminal's own setup) | **−0.23R per trade**, 0 of 9 months positive |
| Opening-range breakouts, VWAP pullbacks, gap plays, prior-day high/low breaks | none beat costs reliably |
| Breakeven or trailing stops on the order-block setup | slightly worse |
| NIFTY noise-area momentum | **slight edge:** about +3% a year on notional, held up out of sample (t ≈ 0.9) |
| A trailing stop on it (half the average daily range) | similar return, about half the drawdown; now used |
| Plus a profit lock (from ₹2,000 per ₹10 lakh, keep 40% of the best profit) | wins more often (62%), but the return falls to about +1% a year; in use by choice |
| Trailing stops on the top/bottom-10 movers | worse in all 14 versions; not used |
| 12-1 momentum, liquid F&O stocks | beat the basket out of sample (about +0.9% a month), but mostly via market beta |
| RSI-2 pullbacks, 55-day breakouts, 1-week / 1-month reversal | no edge |
| Noise-area rule on single stocks, or on the day's top/bottom-10 movers | about −0.07% per trade |

The zones are a map, not a signal.

## Project layout

```
app/
  main.py           FastAPI app and startup
  upstox.py         Upstox feed: instruments, candles, WebSocket ticks, REST fallback, futures OI
  proto/            Upstox Market Data Feed V3 decoder
  terminal/         terminal analytics, alerts, journal, X-Ray, paper broker, Auto Paper, routes
  engine/           strategy engine: data store, paper books and costs, strategies, scoring loop
frontend/           the terminal's pages, client scripts and styles
web/                chart, journal, X-Ray, paper, Auto Paper and engine pages
research/           offline strategy research and RESULTS.md
docs/screenshots/   the images in this README
data/               created at runtime (gitignored): caches and SQLite databases
```

## Data, privacy and limits

- **Local only:** everything runs on your machine. Your token lives in `.env`, and your trades,
  journal and paper accounts in `data/`. Both are gitignored. The server only talks to Upstox;
  the pages load fonts and an animation library from public CDNs.
- **Live feed:** one Upstox WebSocket connection carries about 650 stocks and futures. If it drops,
  the app reconnects with backoff and polls quotes over REST meanwhile.
- **Market data:** data from your Upstox account is for your own use. Showing it to others needs an
  exchange licence, and selling signals in India needs SEBI registration.
- **Survivorship bias:** backtests use today's F&O list, which flatters long-only stock strategies.

## License

MIT, see [LICENSE](LICENSE). Parts of `frontend/` and `app/terminal/` are adapted from MIT-licensed
code by another author; their notice is in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
